# -*- coding: utf-8 -*-
"""Node 7 Step 4：极简等权配仓与最小下游兼容投影。

本模块只做三件事：

1. 确定性卖出优先（EXIT 清仓 / REDUCE 减半）写入 ``TradeAllocation``；
2. 对 Step 3 粗选的容量中军等权分配，按可用预算、单股上限、单板块上限
   与 A 股 100 股整手向下取整裁剪；
3. 生成下游 ``archive_phase2`` / ``decision_plan.assemble`` / ``main.py``
   所需的最小 ``UnifiedScoringResult``、摘要、警告与确定性推理文本。

约束：不评分、不读 Node 1–5 原始字段、除 ``price_fetcher`` 外不联网；
任何行情失败均降级跳过并留警告，绝不向上抛异常。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping

from src.got.node7.risk import RiskPlan
from src.got.schemas import TradeAllocation, UnifiedScoringResult

if TYPE_CHECKING:  # 仅类型标注，避免运行期跨模块耦合
    from src.got.node7.adapter import BoardSpec
    from src.got.node7.holdings_review import HoldingDecision
    from src.got.node7.selector import Candidate

logger = logging.getLogger(__name__)

# 下游 Schema 要求的五维键位；本轮统一置 0.0（不评分，仅保留结构）。
DIMENSION_KEYS: tuple[str, ...] = ("capital", "news", "sector", "tech", "risk")

# 统一扁平分：既非优势也非劣势，仅表示"不评分"。
FLAT_COMPOSITE = 50.0

ACTION_TO_RECOMMENDATION = {
    "EXIT": "sell",
    "REDUCE": "reduce",
    "HOLD": "hold",
}

ACTION_CONFIDENCE = {
    "EXIT": 0.9,
    "REDUCE": 0.8,
    "HOLD": 0.7,
}

BUY_REASONING = "板块容量中军；20日均额排序；等权整手；不评分"
NO_TRADE_SUMMARY = "当日无新开仓/无交易建议，维持现有仓位"


@dataclass
class AllocationResult:
    """Step 4 输出（下游可直接投影到 ``PortfolioDecision``）。"""

    allocations: list[TradeAllocation]
    unified_scoring: list[UnifiedScoringResult]
    summary: str
    warnings: list[str]
    reasoning: str
    bought_symbols: list[str]


def _to_positive_float(value: Any) -> float:
    """尽力转换为正的有限浮点数；失败返回 0.0。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number <= 0:
        return 0.0
    return number


def _normalize_action(value: Any) -> str:
    """持仓动作用大写归一，未知动作保守回落 HOLD。"""
    action = str(value or "HOLD").strip().upper()
    return action if action in ACTION_TO_RECOMMENDATION else "HOLD"


def _as_of_text(as_of: Any) -> str:
    """确定性日期文本；缺省也保持可读。"""
    if isinstance(as_of, date):
        return as_of.isoformat()
    return str(as_of) if as_of is not None else "unknown"


def _holding_scoring(decision: "HoldingDecision") -> UnifiedScoringResult:
    """持仓行的最小统一打分投影：动作/原因码保留，分数扁平。"""
    action = _normalize_action(decision.action)
    return UnifiedScoringResult(
        symbol=decision.symbol,
        name=decision.name or decision.symbol,
        is_holding=True,
        composite_score=FLAT_COMPOSITE,
        dimension_scores={key: 0.0 for key in DIMENSION_KEYS},
        action_recommendation=ACTION_TO_RECOMMENDATION[action],
        confidence=ACTION_CONFIDENCE[action],
        reasoning=decision.reason,
        sector_name=decision.sector_name or None,
        action_reason_code=decision.reason_code,
        sector_available=True,
    )


def _candidate_scoring(
    candidate: "Candidate",
    board_name: str,
    rejection_note: str | None,
) -> UnifiedScoringResult:
    """候选行的最小统一打分投影：保留板块归属与粗选理由。"""
    amount = _to_positive_float(candidate.avg_amt_20d)
    reasoning = (
        f"{board_name} 容量中军；20日均额 {amount:,.0f}；等权整手粗选；不评分"
    )
    if rejection_note:
        reasoning = f"{reasoning}；未配仓：{rejection_note}"
    return UnifiedScoringResult(
        symbol=candidate.symbol,
        name=candidate.name or candidate.symbol,
        is_holding=False,
        composite_score=FLAT_COMPOSITE,
        dimension_scores={key: 0.0 for key in DIMENSION_KEYS},
        action_recommendation="buy_trend",
        confidence=0.7,
        reasoning=reasoning,
        sector_name=board_name,
        sector_classification="actionable",
        sector_available=True,
    )


def _build_exit_allocation(
    decision: "HoldingDecision",
    price: float,
) -> TradeAllocation:
    """EXIT：全部卖出，目标归零。"""
    quantity = int(float(decision.quantity or 0))
    return TradeAllocation(
        symbol=decision.symbol,
        name=decision.name or decision.symbol,
        action="sell",
        target_quantity=0,
        target_value=0.0,
        current_quantity=quantity,
        quantity_delta=-quantity,
        price_range=(price * 0.95, price),
        expected_return=float(decision.pnl_pct_decimal or 0.0),
        stop_loss=0.0,
        risk_reward_ratio=0.0,
        confidence=0.9,
        reasoning=decision.reason,
    )


def _build_reduce_allocation(
    decision: "HoldingDecision",
    price: float,
    stop_loss_threshold: float,
) -> tuple[TradeAllocation | None, str | None]:
    """REDUCE：卖出持仓的一半（100 股向下取整），保留余仓。"""
    quantity = int(float(decision.quantity or 0))
    reduce_quantity = int(float(decision.reduce_quantity or 0))
    if reduce_quantity <= 0:
        return None, "减仓股数<=0，跳过卖出建议"
    if reduce_quantity >= quantity:
        # 契约要求 REDUCE 保留至少 100 股；若上游给出全清数量，交回 EXIT 语义。
        return None, "减仓股数>=持仓股数，需由上游按 EXIT 处置"

    target_quantity = quantity - reduce_quantity
    stop_loss = (
        price * (1 + stop_loss_threshold) if target_quantity > 0 else 0.0
    )
    allocation = TradeAllocation(
        symbol=decision.symbol,
        name=decision.name or decision.symbol,
        action="sell",
        target_quantity=target_quantity,
        target_value=target_quantity * price,
        current_quantity=quantity,
        quantity_delta=-reduce_quantity,
        price_range=(price * 0.98, price),
        expected_return=float(decision.pnl_pct_decimal or 0.0),
        stop_loss=stop_loss,
        risk_reward_ratio=0.0,
        confidence=0.8,
        reasoning=decision.reason,
    )
    return allocation, None


def _safe_price(
    price_fetcher: Callable[[str], float],
    symbol: str,
    warnings: list[str],
) -> float:
    """调用价格源；任何异常/非法值转 0，不向上抛。"""
    try:
        raw = price_fetcher(symbol)
    except Exception as exc:  # noqa: BLE001 - 价格失败不得阻断配仓
        logger.warning("[Node 7] 获取 %s 价格异常: %s", symbol, exc)
        warnings.append(f"行情获取异常 {symbol}：{exc}")
        return 0.0
    price = _to_positive_float(raw)
    if price <= 0:
        logger.warning("[Node 7] %s 价格无效: %r", symbol, raw)
        warnings.append(f"行情价格无效 {symbol}：{raw!r}")
    return price


def _buy_allocation(
    candidate: "Candidate",
    board_name: str,
    price: float,
    quantity: int,
    stop_loss_threshold: float,
    stock_limit: float,
    bar_complete: bool,
) -> TradeAllocation:
    """买入单：等权整手、固定 10% 目标、体制止损。"""
    ratio = (
        round(0.10 / abs(stop_loss_threshold), 2)
        if stop_loss_threshold
        else 0.0
    )
    return TradeAllocation(
        symbol=candidate.symbol,
        name=candidate.name or candidate.symbol,
        action="buy",
        target_quantity=quantity,
        target_value=quantity * price,
        current_quantity=0,
        quantity_delta=quantity,
        price_range=(price * 0.98, price * 1.02),
        expected_return=0.10,
        stop_loss=round(price * (1 + stop_loss_threshold), 2),
        risk_reward_ratio=ratio,
        confidence=0.7,
        reasoning=BUY_REASONING,
        is_ambush_entry=False,
        sector_limit_detail={
            "sector_name": board_name,
            "sector_role": "mainline",
            "stock_limit": stock_limit,
            "branch": "equal_weight",
        },
        intraday_snapshot=not bar_complete,
    )


def _build_summary(allocations: list[TradeAllocation]) -> str:
    """确定性中文摘要：空仓日固定话术，否则卖/买笔数与买入金额。"""
    if not allocations:
        return NO_TRADE_SUMMARY
    sell_count = sum(1 for item in allocations if item.action == "sell")
    buys = [item for item in allocations if item.action == "buy"]
    buy_value = sum(item.target_value for item in buys)
    return (
        f"卖出 {sell_count} 笔、买入 {len(buys)} 笔"
        f"（买入金额合计 ¥{buy_value:,.0f}）。"
    )


def _build_reasoning(
    risk: RiskPlan,
    holding_decisions: Iterable["HoldingDecision"],
    candidates: list["Candidate"],
    allocations: list[TradeAllocation],
    board_meta: Mapping[str, "BoardSpec"],
    buy_budget: float,
    per_budget: float,
    rejection_notes: Mapping[str, str],
    as_of: Any,
    frozen_watchlist_count: int = 0,
) -> str:
    """确定性多段落推理；不使用 LLM。"""
    lines: list[str] = [
        f"Node 7 v2.0 确定性配仓（{_as_of_text(as_of)}）",
        "",
        "【风险约束】",
        (
            f"- 体制={risk.regime}；仓位上限={risk.assessment.position_limit:.0%}；"
            f"当前仓位={risk.current_position_ratio:.1%}；"
            f"止损线={risk.stop_loss_threshold:.1%}"
        ),
        (
            f"- 单股上限={risk.max_single_stock_pct:.0%}；"
            f"单板块上限={risk.max_single_board_pct:.0%}；"
            f"买入预算=¥{buy_budget:,.0f}"
        ),
    ]
    if risk.buy_frozen:
        lines.append("- 当前仓位超过上限：仅冻结新开仓，不强平无告警持仓。")
    if not risk.equity_valid:
        lines.append("- 账户权益异常：回撤缩放回退为无缩放，禁用新开仓。")

    lines.extend(["", "【持仓处置】"])
    holding_lines = 0
    for decision in holding_decisions:
        action = _normalize_action(decision.action)
        lines.append(
            f"- {decision.name or decision.symbol}({decision.symbol}) "
            f"{action}：{decision.reason}"
        )
        holding_lines += 1
    if holding_lines == 0:
        lines.append("- 无持仓处置。")

    lines.extend(["", "【板块粗选】"])
    boards: list[str] = []
    for candidate in candidates:
        if candidate.board_code not in boards:
            boards.append(candidate.board_code)
    if buy_budget <= 0:
        lines.append(
            f"- 买入预算为 ¥0，按约束跳过可执行新开仓粗选（可买板块 {len(board_meta)} 个）；"
            f"只读观察池 {frozen_watchlist_count} 只见 frozen_buy_watchlist"
            "（不进入 allocation/trade_plans）。"
        )
    if not candidates:
        if buy_budget > 0:
            lines.append(
                f"- 无可买候选（可买板块 {len(board_meta)} 个），当日 0 新开仓。"
            )
    else:
        for board_code in boards:
            spec = board_meta.get(board_code)
            board_name = (
                spec.board_name
                if spec is not None
                else next(
                    (
                        candidate.board_name or candidate.board_code
                        for candidate in candidates
                        if candidate.board_code == board_code
                    ),
                    board_code,
                )
            )
            names = [
                f"{candidate.name or candidate.symbol}({candidate.symbol})"
                for candidate in candidates
                if candidate.board_code == board_code
            ]
            lines.append(f"- {board_name}（{board_code}）：{'、'.join(names)}")

    lines.extend(["", "【配仓】"])
    if buy_budget <= 0:
        lines.append("- 买入预算为 0（仓位已满/现金不足/权益异常），当日 0 新开仓。")
    elif not candidates:
        lines.append("- 无粗选候选，当日 0 新开仓。")
    else:
        lines.append(
            f"- 等权每只预算 ¥{per_budget:,.0f}；"
            f"实际买入 {sum(1 for a in allocations if a.action == 'buy')} 只；"
            f"买入金额 ¥{sum(a.target_value for a in allocations if a.action == 'buy'):,.0f}。"
        )
        for allocation in allocations:
            if allocation.action != "buy":
                continue
            lines.append(
                f"- {allocation.name}({allocation.symbol}) 买入 "
                f"{allocation.quantity_delta} 股，"
                f"目标金额 ¥{allocation.target_value:,.0f}，"
                f"止损 {allocation.stop_loss:.2f}。"
            )
        for symbol, note in rejection_notes.items():
            lines.append(f"- {symbol} 未配仓：{note}")
    return "\n".join(lines)


def allocate(
    risk: RiskPlan,
    holding_decisions: Iterable["HoldingDecision"],
    candidates: Iterable["Candidate"],
    portfolio: Mapping[str, Any],
    buy_budget: float,
    price_fetcher: Callable[[str], float],
    as_of: date,
    board_meta: Mapping[str, "BoardSpec"],
    bar_complete: bool = True,
    frozen_watchlist_count: int = 0,
) -> AllocationResult:
    """确定性等权配仓（卖出优先，买入等权整手）。

    Args:
        risk: Step 1 风控计划（体制、硬上限、权益与预算口径）。
        holding_decisions: Step 2 确定性持仓处置结果。
        candidates: Step 3 粗选容量中军（已按板块顺序排列）。
        portfolio: 账户快照（本步不直接读原始字段，仅保留签名兼容）。
        buy_budget: Step 1 计算的新开仓预算（含现金上限）。
        price_fetcher: ``symbol -> price``，唯一允许的行情入口。
        as_of: 运行日（仅用于确定性文本）。
        board_meta: ``board_code -> BoardSpec``。
        bar_complete: 日线是否完整，用于 ``intraday_snapshot`` 标记。
        frozen_watchlist_count: 预算<=0 时只读观察池候选数（仅展示，不参与配仓）。

    Returns:
        ``AllocationResult``：卖出/买入建议、最小评分投影、摘要、警告、
        推理文本与实际买入标的。
    """
    del portfolio  # 输入已由 risk 投影完毕；保留参数以稳定调用契约。

    warnings: list[str] = list(risk.warnings or ())
    allocations: list[TradeAllocation] = []
    bought_symbols: list[str] = []
    rejection_notes: dict[str, str] = {}
    board_specs = board_meta or {}
    candidate_list = list(candidates or ())
    decision_list = list(holding_decisions or ())

    # ── 卖出优先：EXIT 全清 / REDUCE 减半（价格<=0 跳过并留警告）──
    for decision in decision_list:
        action = _normalize_action(decision.action)
        if action not in ("EXIT", "REDUCE"):
            continue

        symbol = decision.symbol
        quantity = int(float(decision.quantity or 0))
        if quantity <= 0:
            warnings.append(f"持仓 {symbol} 数量<=0，跳过卖出建议")
            continue

        price = _to_positive_float(decision.last_price)
        if price <= 0:
            warnings.append(f"持仓 {symbol}({decision.name}) 价格缺失，跳过卖出建议")
            continue

        if action == "EXIT":
            allocations.append(_build_exit_allocation(decision, price))
            continue

        reduce_allocation, note = _build_reduce_allocation(
            decision, price, risk.stop_loss_threshold
        )
        if reduce_allocation is None:
            warnings.append(f"持仓 {symbol} 减仓跳过：{note}")
            continue
        allocations.append(reduce_allocation)

    # ── 买入：等权预算 + 单股/单板块硬上限 + 100 股整手 ──
    equity = _to_positive_float(risk.total_equity)
    # 单股/单板块硬上限以 Step 1 ``RiskPlan`` 为唯一真相源。
    max_single_stock_pct = float(risk.max_single_stock_pct)
    max_single_board_pct = float(risk.max_single_board_pct)
    per_budget = 0.0
    if buy_budget > 0 and candidate_list and equity > 0:
        per_budget = buy_budget / len(candidate_list)
        remaining_budget = float(buy_budget)
        board_spent: dict[str, float] = {}

        for candidate in candidate_list:
            symbol = candidate.symbol
            spec = board_specs.get(candidate.board_code)
            board_name = (
                spec.board_name
                if spec is not None
                else (candidate.board_name or candidate.board_code)
            )

            price = _safe_price(price_fetcher, symbol, warnings)
            if price <= 0:
                rejection_notes[symbol] = "行情价格不可用"
                continue

            board_cap_room = max(
                0.0,
                max_single_board_pct * equity
                - board_spent.get(candidate.board_code, 0.0),
            )
            allowed = min(
                per_budget,
                remaining_budget,
                max_single_stock_pct * equity,
                board_cap_room,
            )
            if allowed <= 0:
                rejection_notes[symbol] = "可用额度<=0（预算/单股/单板块上限已用尽）"
                warnings.append(f"候选 {candidate.name}({symbol}) 跳过：可用额度<=0")
                continue

            quantity = int(math.floor(allowed / price / 100.0) * 100)
            if quantity <= 0:
                note = (
                    f"100 股需 ¥{price * 100:,.0f}，超出可用额度 ¥{allowed:,.0f}"
                )
                rejection_notes[symbol] = note
                warnings.append(f"候选 {candidate.name}({symbol}) 跳过：{note}")
                continue

            allocation = _buy_allocation(
                candidate,
                board_name,
                price,
                quantity,
                risk.stop_loss_threshold,
                max_single_stock_pct,
                bar_complete,
            )
            allocations.append(allocation)
            bought_symbols.append(symbol)

            target_value = allocation.target_value
            remaining_budget -= target_value
            board_spent[candidate.board_code] = (
                board_spent.get(candidate.board_code, 0.0) + target_value
            )

    # ── 最小统一评分投影：持仓行 + 全部入选候选行（含整手被拒）──
    unified_scoring: list[UnifiedScoringResult] = [
        _holding_scoring(decision) for decision in decision_list
    ]
    for candidate in candidate_list:
        spec = board_specs.get(candidate.board_code)
        board_name = (
            spec.board_name
            if spec is not None
            else (candidate.board_name or candidate.board_code)
        )
        unified_scoring.append(
            _candidate_scoring(
                candidate,
                board_name,
                rejection_notes.get(candidate.symbol),
            )
        )

    # ── 告警警告：仅真实 alert/reduce 红灯 ──
    for decision in decision_list:
        level = str(decision.alert_level or "hold").strip().lower()
        if level in ("alert", "reduce"):
            warnings.append(
                f"持仓 {decision.symbol} 触发告警 {level}（{decision.reason_code}），"
                "处置见【持仓处置】"
            )

    summary = _build_summary(allocations)
    reasoning = _build_reasoning(
        risk,
        decision_list,
        candidate_list,
        allocations,
        board_specs,
        float(buy_budget),
        per_budget,
        rejection_notes,
        as_of,
        frozen_watchlist_count=frozen_watchlist_count,
    )

    return AllocationResult(
        allocations=allocations,
        unified_scoring=unified_scoring,
        summary=summary,
        warnings=warnings,
        reasoning=reasoning,
        bought_symbols=bought_symbols,
    )


__all__ = [
    "AllocationResult",
    "BUY_REASONING",
    "DIMENSION_KEYS",
    "FLAT_COMPOSITE",
    "NO_TRADE_SUMMARY",
    "allocate",
]
