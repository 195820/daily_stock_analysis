# -*- coding: utf-8 -*-
"""
决策编排层 v0：交易计划装配与对账（C2，2026-10-15）。

THESIS_STATE_MACHINE: pending step-0
W3-pending: reconcile 对账口径当前只实现单账户（accounts[0]）口径，多账户合并口径待 Step 0 B1 裁决后重列。

职责：
1. assemble: Phase 2 run() 末尾调用，将 allocation 映射为 TradePlanRecord 写入 trade_plans 表
2. reconcile: Phase 2 run() 开头调用，对 pending 计划（plan_date <= as_of）回填执行状态

装配点：portfolio_decision.py run() 末尾（allocation 组装完成后、archive_phase2 前）调 assemble；
        run() 开头调 reconcile 回填昨日状态。两处均 try/except 包裹，失败只 logger.warning 不阻断主流程。
"""

import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Optional

from src.got.schemas import PortfolioDecision, UnifiedContext
from src.storage import TradePlanRecord

logger = logging.getLogger(__name__)

# 持仓快照可选元数据键：不参与 symbol → quantity 映射，避免把元数据当持仓。
_SNAPSHOT_META_KEYS = {"__snapshot_updated_at__", "snapshot_updated_at", "__meta__"}


def _parse_timestamp(value) -> tuple[Optional[datetime], Optional[date]]:
    """将 datetime / date / ISO 字符串解析为 (naive_datetime, date)。"""
    if value is None or isinstance(value, bool):
        return None, None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=None) if value.tzinfo is not None else value
        return dt, dt.date()
    if isinstance(value, date):
        return None, value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None, None
        normalized = text.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(normalized)
            if dt.tzinfo is not None:
                dt = dt.replace(tzinfo=None)
            return dt, dt.date()
        except ValueError:
            pass
        try:
            return None, date.fromisoformat(text[:10])
        except ValueError:
            return None, None
    return None, None


def _extract_snapshot_updated_at(holdings_snapshot, explicit=None):
    """提取快照更新时间：显式参数优先，其次读取快照元数据键。"""
    if explicit is not None:
        return explicit
    if not isinstance(holdings_snapshot, Mapping):
        return None
    for key in ("__snapshot_updated_at__", "snapshot_updated_at"):
        val = holdings_snapshot.get(key)
        if val is not None:
            return val
    meta = holdings_snapshot.get("__meta__")
    if isinstance(meta, Mapping):
        for key in ("snapshot_updated_at", "updated_at"):
            val = meta.get(key)
            if val is not None:
                return val
    return None


def _is_snapshot_newer_than_plan(snapshot_updated_at, plan) -> bool:
    """快照更新时间是否严格晚于计划创建时间（缺失/不可解析返回 False）。"""
    snap_dt, snap_date = _parse_timestamp(snapshot_updated_at)
    if snap_dt is None and snap_date is None:
        return False
    plan_dt, plan_date = _parse_timestamp(getattr(plan, "created_at", None))
    if plan_dt is None and plan_date is None:
        plan_dt, plan_date = _parse_timestamp(getattr(plan, "plan_date", None))
    if plan_dt is None and plan_date is None:
        return False
    if snap_dt is not None and plan_dt is not None:
        return snap_dt > plan_dt
    assert snap_date is not None and plan_date is not None
    return snap_date > plan_date


def _parse_holdings_snapshot(holdings_snapshot) -> Optional[dict]:
    """解析持仓快照 → 可信数量映射（不可信返回 None）。

    约定（2026-12-21 施工包 1.1）：
    - 可信快照：非空 Mapping，且所有非元数据项的值均可转为数值（股数）；
      元数据键 ``__snapshot_updated_at__`` / ``snapshot_updated_at`` / ``__meta__``
      （或任意 ``__`` 前缀键）不参与持仓映射。
    - 空 dict / None / 非 Mapping / 含非法数量 → 返回 None，调用方不得把
      「标的缺失」误判为已清仓。
    - 卖出/减仓未变（``reduced <= 0``）仅在快照更新时间晚于计划创建时间或到达
      ``valid_until`` 时判 ``cancelled``，否则保持 ``pending``。
    """
    if not isinstance(holdings_snapshot, Mapping):
        return None

    quantities: dict = {}
    for key, value in holdings_snapshot.items():
        if key in _SNAPSHOT_META_KEYS or str(key).startswith("__"):
            continue
        if isinstance(value, bool) or value is None:
            return None
        try:
            quantities[str(key)] = float(value)
        except (TypeError, ValueError):
            return None
    if not quantities:
        return None
    return quantities


def _allocation_current_quantity(alloc) -> Optional[float]:
    """卖出/减仓计划的基线持仓股数；缺失或 None 返回 None（兼容旧行）。"""
    raw = getattr(alloc, "current_quantity", None)
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _is_sell_action(action: Optional[str]) -> bool:
    """action 是否属于卖出/减仓（大小写不敏感）。"""
    return str(action or "").lower().startswith(("sell", "reduce"))


def _reference_price(alloc) -> Optional[float]:
    """卖出/减仓参考价：price_range 上限，缺失时回退 target_value/target_quantity。"""
    price_range = getattr(alloc, "price_range", None) or ()
    try:
        prices = [float(price) for price in price_range if price is not None]
    except (TypeError, ValueError):
        prices = []
    if prices:
        return max(prices)
    target_qty = abs(float(getattr(alloc, "target_quantity", 0) or 0))
    target_value = float(getattr(alloc, "target_value", 0) or 0)
    if target_qty > 0:
        return target_value / target_qty
    return None


def allocation_notional(alloc) -> float:
    """交易的行动金额（纯函数，供装配/归档/通知显示复用）。

    - sell/reduce：按实际卖出股数 ``abs(quantity_delta)`` × 参考价
      （``price_range`` 上限；缺失时回退 ``target_value/target_quantity``）；
      卖出计划的 ``target_quantity`` 是计划卖出股数（delta）。
    - buy/hold：沿用 ``target_value``。

    Args:
        alloc: TradeAllocation（或字段兼容对象）

    Returns:
        计划动作金额（卖出为正数名义金额）
    """
    if _is_sell_action(getattr(alloc, "action", "")):
        quantity = abs(float(getattr(alloc, "quantity_delta", 0) or 0))
        if quantity <= 0:
            quantity = abs(
                float(getattr(alloc, "current_quantity", 0) or 0)
                - float(getattr(alloc, "target_quantity", 0) or 0)
            )
        price = _reference_price(alloc)
        if price is None:
            return float(getattr(alloc, "target_value", 0) or 0)
        return quantity * price
    return float(getattr(alloc, "target_value", 0) or 0)


def _add_trading_days(start_date: date, trading_days: int, market: str = "cn") -> date:
    """
    从 start_date 开始偏移 trading_days 个交易日（不含 start_date 本身）。
    
    使用 trading_calendar.is_market_open 逐日 walk，跳过非交易日。
    若 is_market_open 失败（fail-open 返回 True），按自然日偏移兜底。
    
    Args:
        start_date: 起始日期
        trading_days: 偏移交易日数（正数）
        market: 市场代码，默认 'cn'（A 股）
    
    Returns:
        偏移后的日期
    """
    if trading_days <= 0:
        return start_date
    
    try:
        from src.core.trading_calendar import is_market_open
    except ImportError:
        logger.warning("trading_calendar 导入失败，降级为自然日偏移")
        return start_date + timedelta(days=trading_days)
    
    current = start_date
    added = 0
    # 安全阀：最多 walk 30 个自然日（防止无限循环）
    max_walk = 30
    walked = 0
    
    while added < trading_days and walked < max_walk:
        current += timedelta(days=1)
        walked += 1
        # is_market_open fail-open 返回 True（交易日），False 为休市
        if is_market_open(market, current):
            added += 1
    
    if walked >= max_walk:
        logger.warning(f"交易日偏移 walk 达到上限 {max_walk} 日，降级为自然日偏移")
        return start_date + timedelta(days=trading_days)
    
    return current


def _determine_lane(
    action: str, is_ambush_entry: bool, is_exit: bool = False
) -> str:
    """
    根据 action、is_ambush_entry 与是否清仓（is_exit）判定 lane。

    Node 7 v2.0 起 is_ambush_entry 恒为 False（埋伏道已删除），实际只会产出
    'mainline' / 'holding_reduce' / 'holding_exit'；'ambush' 分支仅保留历史
    TradePlanRecord 兼容。

    规则：
    - action 以 sell/reduce 开头（大小写不敏感）→ is_exit ? 'holding_exit' : 'holding_reduce'
    - 否则 is_ambush_entry=True → 'ambush'（新 Node 7 不会出现）
    - 否则 → 'mainline'

    Args:
        action: 交易动作（buy/sell/hold/reduce 等）
        is_ambush_entry: 是否为埋伏仓买入（新 Node 7 恒为 False）
        is_exit: 卖出后目标持仓是否为 0（清仓立即市价退出）

    Returns:
        lane 标识: 'mainline' / 'holding_reduce' / 'holding_exit'
        （历史归档可能含 'ambush'）
    """
    action_lower = str(action or "").lower()
    if action_lower.startswith("sell") or action_lower.startswith("reduce"):
        return "holding_exit" if is_exit else "holding_reduce"
    elif is_ambush_entry:
        return "ambush"
    else:
        return "mainline"


def _find_composite_score(unified_scoring: list, symbol: str) -> Optional[float]:
    """
    在 unified_scoring 中按 symbol 匹配 composite_score。
    
    Args:
        unified_scoring: UnifiedScoringResult 列表
        symbol: 股票代码
    
    Returns:
        composite_score（找不到返回 None）
    """
    for scoring in unified_scoring:
        if scoring.symbol == symbol:
            return scoring.composite_score
    return None


def assemble(
    decision: PortfolioDecision,
    unified: UnifiedContext,
    today: date,
    session=None,
) -> list[TradePlanRecord]:
    """
    装配交易计划：从 decision.allocation 逐条映射为 TradePlanRecord 写入 trade_plans 表。
    
    映射规则：
    - lane ← action 以 sell/reduce 开头时，目标持仓为 0（EXIT）→ 'holding_exit'，
      否则 'holding_reduce'；非卖出时 is_ambush_entry → 'ambush'（Node 7 v2.0 恒为
      False），否则 'mainline'
    - trigger_price ← 卖出减仓取 price_range[0]；holding_exit 为立即市价清仓，
      trigger_price=None；buy 保持 price_range[0]
    - target_quantity / target_value ← buy 沿用同名字段；sell/reduce 写入**计划动作
      数量/名义金额**（卖出股数 = abs(quantity_delta)，缺失时回退
      abs(current_quantity - target_quantity)；金额 = 卖出股数 × price_range 上限）
    - base_quantity ← 仅 sell/reduce 写入 ``TradeAllocation.current_quantity``
      （卖出前基线持仓，供 reconcile 按差值识别部分减仓）；缺失/None 保留 None，
      旧行 NULL 由 reconcile 兼容回退；buy 恒为 None
    - source_composite ← unified_scoring 中该 symbol 的 composite_score（找不到 → None）
    - execution_mode ← lane == 'holding_exit' → 'immediate'，其余 → 'conditional'
    - valid_until ← immediate（holding_exit）为 today（当日立即计划，不展 +3d 条件窗口）；
      conditional 为 today + 3 交易日（trading_calendar 偏移）
    - fill_price / executed_at ← None（保留列，本版不写）
    - tranches ← None（本版不分批）
    
    卖出/减仓装配前自动过期同标的更早的 pending 卖单（plan_date < today，且旧行
    lane/action 属于 sell/reduce/holding_reduce/holding_exit），避免旧卖单次日与新单
    并存后同时执行；当日同标的重跑行与 pending 买单不受影响。
    UPSERT 语义：(plan_date, symbol, action) 已存在 → 更新字段；不存在 → 插入。
    全程 try/except，异常 logger.warning 后返回已成功部分，不抛出。

    ``written`` 语义：自建 session 只有在 ``commit()`` 成功后才把记录计入返回值；
    commit 失败立即 rollback 并返回空列表，绝不把未提交记录误报为已写入。
    外部传入 session 由调用方 commit，本函数只做 flush 校验，不代替调用方提交。
    
    Args:
        decision: PortfolioDecision（Phase 2 输出）
        unified: UnifiedContext（聚合节点输出，用于查 composite_score）
        today: 计划日期（由调用方显式传入）
        session: SQLAlchemy Session（可选；为 None 时自建，用完提交关闭）
    
    Returns:
        成功写入的 TradePlanRecord 列表
    """
    written: list[TradePlanRecord] = []
    staged: list[TradePlanRecord] = []
    own_session = session is None
    
    try:
        if own_session:
            from src.storage import DatabaseManager
            db = DatabaseManager()
            session = db.get_session()
            # 返回值在 finally close() 之后才被接线层读取（assemble_log_lines）；
            # sessionmaker 缺省 expire_on_commit=True 会在 commit 时过期全部属性，
            # 关闭后读取即 DetachedInstanceError → 成功装配被误报成「装配失败」。
            # 自建 session 关闭后不再复用，仅要求属性可读，故关掉自动过期；
            # 外部传入 session 的生命周期归调用方，不在此改动。
            session.expire_on_commit = False
        
        # 条件计划预计算 valid_until（today + 3 交易日）；立即计划当日有效
        conditional_valid_until = _add_trading_days(today, 3)
        
        for alloc in decision.allocation:
            try:
                # 判定 lane（卖出后目标持仓为 0 → holding_exit 立即清仓）
                is_sell = _is_sell_action(alloc.action)
                is_exit = is_sell and float(alloc.target_quantity or 0) <= 0
                lane = _determine_lane(alloc.action, alloc.is_ambush_entry, is_exit)

                # 提取 trigger_price（EXIT 为市价清仓，不设 -5% 触发价）
                if is_exit:
                    trigger_price = None
                else:
                    trigger_price = alloc.price_range[0] if alloc.price_range else None
                
                # 卖出/减仓基线持仓：用于 reconcile 按前后股数差值判定执行/部分执行
                base_quantity = (
                    _allocation_current_quantity(alloc) if is_sell else None
                )

                # 计划动作数量/金额：卖出写卖出股数与卖出名义金额，买入沿用同名字段
                if is_sell:
                    action_quantity = abs(float(getattr(alloc, "quantity_delta", 0) or 0))
                    if action_quantity <= 0:
                        action_quantity = abs(
                            float(getattr(alloc, "current_quantity", 0) or 0)
                            - float(getattr(alloc, "target_quantity", 0) or 0)
                        )
                    ref_price = _reference_price(alloc)
                    plan_target_value = (
                        action_quantity * ref_price
                        if ref_price is not None
                        else float(getattr(alloc, "target_value", 0) or 0)
                    )
                    plan_target_quantity = action_quantity
                else:
                    plan_target_quantity = float(alloc.target_quantity)
                    plan_target_value = float(alloc.target_value)
                
                # 执行语义：holding_exit 为当日立即计划，其余为条件窗口计划
                execution_mode = 'immediate' if lane == 'holding_exit' else 'conditional'
                valid_until = today if execution_mode == 'immediate' else conditional_valid_until
                
                # 查找 source_composite
                source_composite = _find_composite_score(decision.unified_scoring, alloc.symbol)
                
                # 新卖单装配前，先过期同标的更早的 pending 卖单，避免旧单次日继续执行
                if is_sell:
                    stale_plans = session.query(TradePlanRecord).filter(
                        TradePlanRecord.symbol == alloc.symbol,
                        TradePlanRecord.plan_date < today,
                        TradePlanRecord.execution_status == 'pending',
                    ).all()
                    expired_plan_ids = []
                    for stale in stale_plans:
                        stale_lane = str(getattr(stale, "lane", None) or "").lower()
                        if stale_lane in ("holding_reduce", "holding_exit") or _is_sell_action(
                            getattr(stale, "action", None)
                        ):
                            stale.execution_status = 'expired'
                            expired_plan_ids.append(getattr(stale, "id", None))
                    if expired_plan_ids:
                        logger.info(
                            f"交易计划自动过期旧卖单 {len(expired_plan_ids)} 条"
                            f"（被新卖单覆盖）: {alloc.symbol} @ {today}"
                        )

                # UPSERT：查 (plan_date, symbol, action) 是否已存在
                existing = session.query(TradePlanRecord).filter(
                    TradePlanRecord.plan_date == today,
                    TradePlanRecord.symbol == alloc.symbol,
                    TradePlanRecord.action == alloc.action,
                ).first()
                
                if existing:
                    # 同日重跑：更新字段（UPSERT 语义）；仅对未成交状态（如 cancelled/expired）
                    # 重新置 pending，避免覆盖已对账的 executed/partial 记录。
                    existing.name = alloc.name
                    existing.lane = lane
                    if existing.execution_status not in ('executed', 'partial'):
                        existing.execution_status = 'pending'
                    existing.target_quantity = float(plan_target_quantity)
                    existing.target_value = float(plan_target_value)
                    existing.trigger_price = trigger_price
                    existing.valid_until = valid_until
                    existing.execution_mode = execution_mode
                    existing.source_composite = source_composite
                    # 卖出/减仓写入基线持仓；alloc 缺失时保留旧行值，买入恒置 None
                    if base_quantity is not None or not is_sell:
                        existing.base_quantity = base_quantity
                    # blocked_reason 保留原值（GATE-1 拦截原因不应被覆盖）
                    logger.info(f"交易计划已更新（同日重跑）: {alloc.symbol} {alloc.action} @ {today}")
                    staged.append(existing)
                else:
                    # 新插入
                    record = TradePlanRecord(
                        plan_date=today,
                        symbol=alloc.symbol,
                        name=alloc.name,
                        lane=lane,
                        action=alloc.action,
                        target_quantity=float(plan_target_quantity),
                        target_value=float(plan_target_value),
                        base_quantity=base_quantity,
                        target_weight=None,  # 本版不计算权重
                        trigger_price=trigger_price,
                        valid_until=valid_until,
                        execution_mode=execution_mode,
                        tranches=None,  # 本版不分批
                        execution_status='pending',
                        source_composite=source_composite,
                        blocked_reason='',
                    )
                    session.add(record)
                    staged.append(record)
                    logger.info(f"交易计划已创建: {alloc.symbol} {alloc.action} @ {today}")
            
            except Exception as e:
                logger.warning(f"装配交易计划失败（跳过）: {alloc.symbol} {alloc.action} - {e}")
                continue
        
        if own_session:
            session.commit()
            written = staged
            logger.info(f"交易计划装配完成: {len(written)} 条 @ {today}")
        else:
            # 外部 session 由调用方 commit：仅 flush 校验可落库，不代替提交；
            # flush 失败时不返回未落库记录，避免日志层误报「写入」。
            session.flush()
            written = staged
    
    except Exception as e:
        logger.warning(f"交易计划装配整体失败: {e}")
        written = []
        if own_session and session:
            try:
                session.rollback()
            except Exception:
                pass
    
    finally:
        if own_session and session:
            try:
                session.close()
            except Exception:
                pass
    
    return written


def _close_buy_plan_anchors(session, symbols: set[str]) -> int:
    """买入计划 cancelled 时关闭对应 open thesis（Node 7 v2.0 已无埋伏快照锚）。

    根因（2026-11-02 I-4）：reconcile 只改 trade_plans.execution_status，计划取消后
    `holding_thesis_snapshots` 仍 open，污染下一轮持仓回查（002741/002093 只有
    cancelled buy plan、无持仓，却仍被当 open）。仅关闭「买入计划取消且快照无持仓」
    的 thesis 锚；partial/executed 不在此列。
    """
    if not symbols:
        return 0
    from src.storage import HoldingThesisRecord

    closed_thesis = (
        session.query(HoldingThesisRecord)
        .filter(
            HoldingThesisRecord.symbol.in_(symbols),
            HoldingThesisRecord.is_open == True,  # noqa: E712
        )
        .update(
            {"is_open": False, "lifecycle_state": "closed"},
            synchronize_session=False,
        )
    )
    if closed_thesis:
        logger.info(
            "买入计划取消 → 关闭 thesis 锚 %d 条（%s）",
            closed_thesis, ", ".join(sorted(symbols)),
        )
    return closed_thesis


def _resolve_execution_mode(plan) -> str:
    """计划执行语义：优先读 execution_mode；存量旧行（NULL）按 lane/action 推断。

    - lane == 'holding_exit'，或 sell/reduce 且 target_quantity <= 0 → 'immediate'
    - 其余 → 'conditional'
    """
    mode = getattr(plan, "execution_mode", None)
    if mode:
        return str(mode)
    if plan.lane == "holding_exit":
        return "immediate"
    if _is_sell_action(plan.action) and float(plan.target_quantity or 0) <= 0:
        return "immediate"
    return "conditional"


def reconcile(
    as_of: date,
    holdings_snapshot: Optional[dict],
    session=None,
    *,
    snapshot_updated_at=None,
) -> list[TradePlanRecord]:
    """
    对账交易计划：读 plan_date <= as_of 且 execution_status='pending' 的全部行，
    与 holdings_snapshot 比对，回填执行状态。显式以 as_of 为对账时钟，不读宿主
    系统当前日期，便于历史回放。

    持仓快照约定（2026-12-21 施工包 1.1）：
    - 只有「可信非空快照」（非空 Mapping 且所有持仓数量可转数值）才把
      ``symbol not in snapshot`` 视为 ``actual_qty=0``（已清仓）；空 dict / None /
      非法值视为不可信，保持 pending（除非已过期），绝不误判清仓。
    - 卖出/减仓且有 ``base_quantity`` 时，``reduced <= 0`` 仅在**快照更新时间晚于
      计划创建时间（``snapshot_updated_at`` 或快照元数据键）或到达 ``valid_until``**
      时判 ``cancelled``（超期判 ``expired``），否则保持 ``pending``。
    - 兼容既有调用 ``reconcile(as_of, {symbol: qty})``。

    对账规则（单账户口径，W3-pending：多账户合并口径待 Step 0 B1 裁决后重列）：
    - 执行语义 execution_mode：优先取 plan.execution_mode；存量旧行按 lane 推断
      （holding_exit，或 sell/reduce 且 target_quantity <= 0 → immediate，否则 conditional）
    - 卖出/减仓且有 ``base_quantity``（卖出前基线持仓，新装配行）：
      ``reduced = base_quantity - actual_qty``；``actual_qty == 0`` 或
      ``reduced >= target_quantity`` → 'executed'；``0 < reduced < target_quantity``
      → 'partial'（既有枚举，直接结案）；``reduced <= 0`` 时，若已过 ``valid_until``
      → 'expired'，若快照更新时间晚于计划创建时间或到达 ``valid_until``（或 immediate
      次日未动）→ 'cancelled'，否则保持 'pending'。
      快照不可信时保持 pending（除非已过期）。
    - ``base_quantity`` 为 NULL 的旧行保留兼容回退：
      - immediate 计划：不被 valid_until 过期，直接按持仓快照评估；但 legacy 守卫例外：
        lane == 'holding_reduce' 且 execution_mode 为 NULL 的旧行（仅因 target_quantity <= 0
        被推断为 immediate）若 valid_until < as_of，仍先判 'expired'，不进持仓评估
      - conditional 计划：valid_until 非空且 valid_until < as_of 且仍 pending → 先判
        'expired'，再做持仓比对
      - buy 计划（数量语义 = 期望持仓量）：票在快照且数量 >= target_quantity*0.5 →
        'executed'；票在但 < 半仓 → 'partial'；票不在 → 'cancelled'
      - 立即清仓计划：
        数量语义 = 卖出的股数，不评估触发价，只看当日持仓快照——快照数量 <= 0 →
        'executed'；0 < 当前持仓 < plan.target_quantity → 'partial'（部分卖出）；
        其余（仍持有 >= 卖出目标或旧计划无卖出股数）→ 'cancelled'
      - 其余 sell/reduce 计划（holding_reduce 道，数量语义 = 期望减掉的量）：票已从快照
        消失 → 'executed'（卖光即全额执行）；票仍在 → 'cancelled'（缺昨日基线无法算减掉量）

    状态写回 + updated_at 由 ORM onupdate 承担。
    全程 try/except，异常 logger.warning 后返回已成功部分，不抛出。
    自建 session 仅在 commit() 成功后返回已更新记录；commit 失败 rollback 返回空。

    Args:
        as_of: 对账基准日期（显式时钟；扫描 plan_date <= as_of 的 pending 计划）
        holdings_snapshot: 当日持仓快照 dict，symbol → 数量（股）；可携带
            ``__snapshot_updated_at__`` / ``snapshot_updated_at`` / ``__meta__`` 元数据
        session: SQLAlchemy Session（可选；为 None 时自建，用完提交关闭）
        snapshot_updated_at: 快照更新时间（date/datetime/ISO 字符串，显式优先于快照元数据）

    Returns:
        状态已更新的 TradePlanRecord 列表
    """
    updated: list[TradePlanRecord] = []
    staged: list[TradePlanRecord] = []
    cancelled_buy_symbols: set[str] = set()
    own_session = session is None
    resolved_updated_at = _extract_snapshot_updated_at(
        holdings_snapshot, explicit=snapshot_updated_at
    )
    snapshot_map = _parse_holdings_snapshot(holdings_snapshot)
    snapshot_trusted = snapshot_map is not None
    
    try:
        if own_session:
            from src.storage import DatabaseManager
            db = DatabaseManager()
            session = db.get_session()
            # 同 assemble：返回值在 close() 后由 reconcile_log_lines 读取，关掉 commit 过期，
            # 否则对账成功也会被日志层 DetachedInstanceError 误报成「对账失败」。
            session.expire_on_commit = False
        
        # 读全部到期未决计划（跨日扫描，不限于昨日）
        pending_plans = session.query(TradePlanRecord).filter(
            TradePlanRecord.plan_date <= as_of,
            TradePlanRecord.execution_status == 'pending',
        ).all()
        
        for plan in pending_plans:
            try:
                _mode = _resolve_execution_mode(plan)
                # 仅 conditional 计划检查有效期（immediate 当日立即执行，不按 valid_until 过期）；
                # legacy 守卫：holding_reduce 且 execution_mode 为 NULL 的旧行只是被
                # target_quantity <= 0 推断成 immediate，仍须按 valid_until 过期。
                _legacy_holding_reduce = (
                    plan.lane == 'holding_reduce'
                    and not getattr(plan, 'execution_mode', None)
                )
                _is_sell = (plan.lane in ('holding_reduce', 'holding_exit')) or (
                    (plan.action or '').lower().startswith(('sell', 'reduce'))
                )
                _plan_sell_qty = float(plan.target_quantity or 0)
                _is_immediate_exit = _mode == 'immediate'

                _valid_until = getattr(plan, 'valid_until', None)
                if isinstance(_valid_until, datetime):
                    _valid_until = _valid_until.date()
                _as_of_date = as_of.date() if isinstance(as_of, datetime) else as_of
                _expired = (
                    _valid_until is not None
                    and _valid_until < _as_of_date
                    and (_mode != 'immediate' or _legacy_holding_reduce)
                )

                _base_raw = getattr(plan, 'base_quantity', None)
                _base_qty = None
                if _base_raw is not None:
                    try:
                        _base_qty = float(_base_raw)
                    except (TypeError, ValueError):
                        _base_qty = None
                _has_base = _is_sell and _base_qty is not None and _base_qty > 0

                if _has_base:
                    # 截图差值对账：reduced = 卖出前基线 - 当前实际持仓
                    if not snapshot_trusted:
                        # 快照缺失/不可信：不误判清仓，仅按有效期过期
                        if _expired:
                            plan.execution_status = 'expired'
                            staged.append(plan)
                            logger.info(
                                f"交易计划已过期: {plan.symbol} {plan.action} @ {as_of}"
                            )
                        continue

                    actual_qty = snapshot_map.get(plan.symbol, 0.0)
                    reduced = float(_base_qty) - actual_qty
                    target_qty = _plan_sell_qty
                    if actual_qty <= 0:
                        plan.execution_status = 'executed'
                        logger.info(
                            f"卖出计划已执行（票消失）: {plan.symbol} {plan.action} @ {as_of}"
                        )
                    elif target_qty > 0 and reduced >= target_qty:
                        plan.execution_status = 'executed'
                        logger.info(
                            f"卖出计划已执行（减仓 {reduced:.0f}/{target_qty:.0f}）: "
                            f"{plan.symbol} {plan.action} @ {as_of}"
                        )
                    elif target_qty > 0 and reduced > 0:
                        plan.execution_status = 'partial'
                        logger.info(
                            f"卖出计划部分执行（减仓 {reduced:.0f}/{target_qty:.0f}）: "
                            f"{plan.symbol} {plan.action} @ {as_of}"
                        )
                    elif target_qty <= 0 and reduced > 0:
                        plan.execution_status = 'executed'
                        logger.info(
                            f"卖出计划已执行（减仓 {reduced:.0f}）: "
                            f"{plan.symbol} {plan.action} @ {as_of}"
                        )
                    else:
                        # reduced <= 0：先检查是否已过 valid_until；否则仅在快照更新时间
                        # 晚于计划创建时间或到达 valid_until 时判 cancelled，其余保持 pending。
                        if _expired:
                            plan.execution_status = 'expired'
                            logger.info(
                                f"卖出计划已过期（持仓未变）: {plan.symbol} {plan.action} @ {as_of}"
                            )
                            staged.append(plan)
                            continue
                        _snapshot_newer = _is_snapshot_newer_than_plan(
                            resolved_updated_at, plan
                        )
                        _reached_valid_until = (
                            _valid_until is not None and _as_of_date >= _valid_until
                        )
                        if _snapshot_newer or _reached_valid_until:
                            plan.execution_status = 'cancelled'
                            logger.info(
                                f"卖出计划未执行（持仓未变）: {plan.symbol} {plan.action} @ {as_of}"
                            )
                            staged.append(plan)
                        else:
                            logger.debug(
                                "卖出计划保持 pending（快照未更新且未到期）: %s %s @ %s",
                                plan.symbol, plan.action, as_of,
                            )
                        continue
                    staged.append(plan)
                    continue

                # 兼容旧行（base_quantity NULL）与买入计划：过期优先
                if _expired:
                    plan.execution_status = 'expired'
                    staged.append(plan)
                    logger.info(f"交易计划已过期: {plan.symbol} {plan.action} @ {as_of}")
                    continue

                if not snapshot_trusted:
                    # 快照缺失/不可信：不得把标的缺失当作已清仓，保持 pending
                    logger.debug(
                        "对账保持 pending（持仓快照不可信）: %s %s @ %s",
                        plan.symbol, plan.action, as_of,
                    )
                    continue

                # 比对持仓快照（可信非空快照：缺失标的视为 0 股）
                current_quantity = snapshot_map.get(plan.symbol, 0.0)

                if _is_immediate_exit:
                    # 立即清仓：不评估触发价，只看持仓快照
                    if current_quantity <= 0:
                        plan.execution_status = 'executed'
                        logger.info(f"清仓计划已执行（票消失）: {plan.symbol} {plan.action} @ {as_of}")
                    elif _plan_sell_qty > 0 and current_quantity < _plan_sell_qty:
                        plan.execution_status = 'partial'
                        logger.info(
                            f"清仓计划部分执行（剩余 {current_quantity}/{_plan_sell_qty:.0f}）: "
                            f"{plan.symbol} {plan.action} @ {as_of}"
                        )
                    else:
                        plan.execution_status = 'cancelled'
                        logger.info(f"清仓计划未执行（票仍在）: {plan.symbol} {plan.action} @ {as_of}")
                elif current_quantity == 0:
                    # 票消失：buy 道 = 未成交取消；sell/reduce 道 = 卖光全执行（语义反转修复）
                    if _is_sell:
                        plan.execution_status = 'executed'
                        logger.info(f"卖出计划已执行（票消失）: {plan.symbol} {plan.action} @ {as_of}")
                    else:
                        plan.execution_status = 'cancelled'
                        cancelled_buy_symbols.add(plan.symbol)
                        logger.info(f"买入计划已取消（票消失）: {plan.symbol} {plan.action} @ {as_of}")
                elif _is_sell:
                    # 卖出计划票仍在：缺昨日基线无法算减掉量，只判 cancelled（见 docstring）
                    plan.execution_status = 'cancelled'
                    logger.info(f"卖出计划未执行（票仍在）: {plan.symbol} {plan.action} @ {as_of}")
                else:
                    # 买入计划票在快照
                    target_qty = plan.target_quantity or 0
                    half_target = target_qty * 0.5

                    if current_quantity >= half_target:
                        plan.execution_status = 'executed'
                        logger.info(f"买入计划已执行: {plan.symbol} {plan.action} @ {as_of}")
                    else:
                        plan.execution_status = 'partial'
                        logger.info(f"买入计划部分执行: {plan.symbol} {plan.action} @ {as_of}")

                staged.append(plan)

            except Exception as e:
                logger.warning(f"对账交易计划失败（跳过）: {plan.symbol} {plan.action} @ {as_of} - {e}")
                continue
        
        if cancelled_buy_symbols:
            try:
                _close_buy_plan_anchors(session, cancelled_buy_symbols)
            except Exception as e:
                logger.warning(f"买入计划取消后关闭 thesis 锚失败（不阻断对账）: {e}")

        if own_session:
            session.commit()
            updated = staged
            logger.info(f"交易计划对账完成: {len(updated)} 条 @ {as_of}")
        else:
            # 外部 session 由调用方 commit；返回值只代表已更新的内存记录
            updated = staged

    except Exception as e:
        logger.warning(f"交易计划对账整体失败: {e}")
        updated = []
        if own_session and session:
            try:
                session.rollback()
            except Exception:
                pass
    
    finally:
        if own_session and session:
            try:
                session.close()
            except Exception:
                pass
    
    return updated


# =============================================================================
# 人读日志行（纯函数，2026-10-20）
# =============================================================================
# run() 的 reconcile/assemble 接线处把返回值转成人读行，透传进
# PortfolioDecision.trade_plan_log → reasoning.md Node 7 段的「决策编排层」子块。
# 纯函数：无 IO、无副作用、可单测；异常路径也产一行（失败要可见，但不阻断主流程）。

def reconcile_log_lines(
    day: date, updated: list, error: Optional[str] = None
) -> list[str]:
    """昨日对账回填结果 → reasoning.md 人读行。

    Args:
        day: 对账目标日（昨日交易日）
        updated: reconcile 返回的状态已更新记录列表（空列表=无 pending 计划）
        error: 接线层捕获的异常字符串（None=未失败）
    """
    if error:
        return [f"昨日对账({day})失败（不阻断）: {error}"]
    if not updated:
        return [f"昨日对账({day}): 无 pending 计划待回填"]
    lines = [f"昨日对账({day}): {len(updated)} 条状态回填"]
    for p in updated:
        _plan_id = getattr(p, "id", None)
        _plan_date = getattr(p, "plan_date", None)
        if _plan_id is None and _plan_date is None:
            # 轻量记录（无 id/plan_date 字段）保持旧格式
            lines.append(
                f"- [{getattr(p, 'lane', '') or '-'}] {getattr(p, 'symbol', '')} "
                f"{getattr(p, 'action', '')} → {getattr(p, 'execution_status', '')}"
            )
        else:
            lines.append(
                f"- [{getattr(p, 'lane', '') or '-'}] {getattr(p, 'symbol', '')} "
                f"{getattr(p, 'action', '')} → {getattr(p, 'execution_status', '')} "
                f"(id={_plan_id if _plan_id is not None else '-'}, "
                f"plan_date={_plan_date if _plan_date is not None else '-'})"
            )
    return lines


def assemble_log_lines(written: list, error: Optional[str] = None) -> list[str]:
    """当日计划装配结果 → reasoning.md 人读行。

    Args:
        written: assemble 返回的成功写入记录列表（空列表=allocation 为空或无写入）
        error: 接线层捕获的异常字符串（None=未失败）
    """
    if error:
        return [f"当日计划装配失败（不阻断）: {error}"]
    if not written:
        return ["当日计划装配: allocation 为空，无计划写入"]
    lines = [f"当日计划装配: {len(written)} 条写入 trade_plans"]
    for p in written:
        _qty = float(getattr(p, "target_quantity", 0) or 0)
        _trigger = getattr(p, "trigger_price", None)
        if _trigger is not None:
            try:
                _trigger_txt = f"¥{float(_trigger):.2f}"
            except (TypeError, ValueError):
                _trigger_txt = "—"
        else:
            _trigger_txt = "—"
        _valid_until = getattr(p, "valid_until", None)
        lines.append(
            f"- [{getattr(p, 'lane', '') or '-'}] {getattr(p, 'symbol', '')} "
            f"{getattr(p, 'action', '')} {_qty:.0f}股 @参考底价 {_trigger_txt} → "
            f"{getattr(p, 'execution_status', '')}（有效至 {_valid_until or '—'}）"
        )
    return lines
