# -*- coding: utf-8 -*-
"""持仓上下文构建器（Phase 1 供数，持仓模块三原则接线 H1，2026-10-27）。

原则②「持仓内容必须由前序 Node 节点提供分析数据」的第一跳：
GOT 编排器在 Phase 1 头部构建一次 `HoldingsContext`，供 Node 2/3/6 消费。

范围纪律（刻意收窄，避免把 Phase 2 的职责搬进来）：
- 只读两处真相源：`PortfolioService.get_portfolio_snapshot()`（账户/持仓）+ SQLite
  `holding_thesis_snapshots`（入口锚）。
- 零 LLM、零新增爬虫、零决策：不判断买卖，只把「持仓是什么、入口锚在哪」供给下游。
- 失败一律 fail-open：返回 `status="degraded"` 的空壳（下游按无持仓处理），
  绝不阻断 GOT 主流程（与影子/旁挂产物同一纪律）。

入口锚口径：thesis 是唯一入场锚源（B2-c）。Node 7 v2.0 已删除埋伏快照，
`entry_source` 只会是 `thesis` / `none`；`entry_source_counts` 保留 `ambush: 0`
仅为 HoldingsContext schema 兼容（历史归档字段）。
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Optional

from src.got.schemas import HoldingBrief, HoldingsContext

logger = logging.getLogger(__name__)


def _merge_positions(portfolio: dict[str, Any]) -> list[dict[str, Any]]:
    """全账户去重合并（与 `PortfolioDecisionNode._all_positions` 同口径 B1-b）。

    symbol 重复时取先出现者（账户顺序即 service 返回顺序）。单账户现状下与
    `accounts[0].positions` 等价。
    """
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for account in (portfolio.get("accounts") or []):
        for pos in (account.get("positions") or []):
            symbol = str(pos.get("symbol") or "")
            if not symbol:
                continue
            if symbol in seen:
                continue
            seen.add(symbol)
            merged.append(pos)
    return merged


def _load_theses(symbols: list[str], session=None) -> dict[str, Any]:
    """每 symbol 取 entry_date 最新一条 open thesis（与 `_load_holding_theses` 同口径）。

    读失败 → 空 dict（调用方据此标 entry_source=none，不阻断）。
    """
    if not symbols:
        return {}
    own_session = session is None
    try:
        from src.storage import DatabaseManager, HoldingThesisRecord

        if own_session:
            session = DatabaseManager().get_session()
        records = (
            session.query(HoldingThesisRecord)
            .filter(
                HoldingThesisRecord.is_open == True,  # noqa: E712
                HoldingThesisRecord.symbol.in_(symbols),
            )
            .order_by(HoldingThesisRecord.entry_date.desc())
            .all()
        )
        result: dict[str, Any] = {}
        for r in records:
            if r.symbol not in result:
                result[r.symbol] = r
        return result
    except Exception as exc:  # noqa: BLE001 — 供数失败降级，绝不阻断 Phase 1
        logger.debug("[Holdings] thesis 读取失败（降级 entry_source=none）: %s", exc)
        return {}
    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception:
                pass


def _fetch_snapshot() -> dict[str, Any]:
    """读取持仓快照（唯一 IO 入口，便于测试注入 portfolio=...）。"""
    try:
        from src.services.portfolio_service import PortfolioService

        return PortfolioService().get_portfolio_snapshot() or {}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"持仓快照读取失败: {exc}") from exc


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _norm_member_code(value: Any) -> str:
    """成分代码归一化（`_norm_code` 同口径：纯数字补足 6 位）。"""
    text = str(value).strip()
    if text.isdigit():
        return text.zfill(6)
    return text


def _board_code_index(as_of: Optional[date]) -> dict[str, list[str]]:
    """当日 PIT 成分表反查：``{stock_code: [board_code, ...]}``（确定性，不经名称模糊匹配）。

    读取 `src.got.node2.sector_tiers.load_tier_metadata`（PIT 优先、缺失回退缓存），
    反转 ``meta.members = {board_code: {"codes": [...]}}``，并过滤到 314 定稿
    词表（leaf_industry + concept_universe），避免 raw_hierarchy/industry_x
    等父级汇总板进入持仓资金状态反查。任何异常（模块缺失、磁盘快照缺失、
    结构不符）一律 warning + 空索引，不阻断 Phase 1。
    """
    try:
        from src.got.node2.sector_tiers import load_tier_metadata, split_universe

        meta = load_tier_metadata(as_of=(as_of or date.today()))
        members = getattr(meta, "members", None) or {}
        if not isinstance(members, dict):
            logger.warning("[Holdings] PIT 成分表结构异常（members 非 dict），board_codes 留空")
            return {}
        leaf_codes = getattr(meta, "leaf_codes", None)
        if leaf_codes:
            universe = split_universe(members, leaf_codes)
            valid_codes = set(universe.get("leaf_industry") or {}) | set(
                universe.get("concept_universe") or {}
            )
            if valid_codes:
                members = {
                    code: payload
                    for code, payload in members.items()
                    if str(code).strip() in valid_codes
                }

        inverted: dict[str, set[str]] = {}
        for board_code, payload in members.items():
            board = str(board_code).strip()
            if not board:
                continue
            codes = payload.get("codes") if isinstance(payload, dict) else getattr(payload, "codes", None)
            if not codes:
                continue
            for code in codes:
                stock = _norm_member_code(code)
                if stock:
                    inverted.setdefault(stock, set()).add(board)
        return {symbol: sorted(boards) for symbol, boards in inverted.items()}
    except Exception as exc:  # noqa: BLE001 — 供数失败降级为空索引，绝不阻断
        logger.warning("[Holdings] PIT 成分表反查失败（board_codes 留空）: %s", exc)
        return {}


def build_holdings_context(
    as_of: Optional[date] = None,
    portfolio: Optional[dict[str, Any]] = None,
    session=None,
) -> HoldingsContext:
    """构建 Phase 1 持仓上下文。

    Args:
        as_of: 业务日（仅记入 generated_at，不影响读取口径；持仓快照恒为「当前」）
        portfolio: 持仓快照（None → 直读 PortfolioService；测试可注入）
        session: SQLAlchemy Session（None → 自建并关闭；测试可注入内存库）

    Returns:
        HoldingsContext：
        - status=normal：有持仓
        - status=empty：无持仓账户（下游全部按「无持仓诉求」处理）
        - status=degraded：读取失败（error 记原因，下游同样按无持仓处理）
    """
    try:
        snapshot = portfolio if portfolio is not None else _fetch_snapshot()
    except Exception as exc:  # noqa: BLE001 — 供数失败不阻断 GOT
        logger.warning("[Holdings] 持仓上下文构建降级: %s", exc)
        return HoldingsContext(
            status="degraded",
            error=str(exc),
            generated_at=datetime.now(),
        )

    raw_positions = _merge_positions(snapshot)
    if not raw_positions:
        return HoldingsContext(status="empty", generated_at=datetime.now())

    symbols = [str(p.get("symbol") or "") for p in raw_positions if p.get("symbol")]
    board_index = _board_code_index(as_of)
    theses = _load_theses(symbols, session=session)

    positions: list[HoldingBrief] = []
    sector_wishes: list[str] = []
    catalyst_ids: list[str] = []
    source_counts = {"thesis": 0, "ambush": 0, "none": 0}

    for pos in raw_positions:
        symbol = str(pos.get("symbol") or "")
        if not symbol:
            continue
        thesis = theses.get(symbol)
        entry_source = "thesis" if thesis is not None else "none"
        source_counts[entry_source] = source_counts.get(entry_source, 0) + 1

        sector_name = str(getattr(thesis, "sector_name", "") or "") if thesis else ""
        catalyst_id = str(getattr(thesis, "catalyst_event_id", "") or "") if thesis else ""
        primary_board_code = str(getattr(thesis, "primary_board_code", "") or "") if thesis else ""
        if sector_name and sector_name not in sector_wishes:
            sector_wishes.append(sector_name)
        if catalyst_id and catalyst_id not in catalyst_ids:
            catalyst_ids.append(catalyst_id)

        positions.append(HoldingBrief(
            symbol=symbol,
            name=str(pos.get("name") or ""),
            quantity=_to_float(pos.get("quantity")),
            avg_cost=_to_float(pos.get("avg_cost", pos.get("cost_price"))),
            last_price=_to_float(pos.get("last_price", pos.get("current_price"))),
            market_value=_to_float(pos.get("market_value")),
            unrealized_pnl_pct=_to_float(pos.get("unrealized_pnl_pct")),
            sector_name=sector_name,
            catalyst_event_id=catalyst_id,
            entry_source=entry_source,
            board_codes=board_index.get(symbol, []),
            primary_board_code=primary_board_code,
        ))

    zero_board = sum(1 for p in positions if not p.board_codes)
    logger.info(
        "[Holdings] PIT 成分反查: %d/%d 只持仓命中 board_code（%d 只留空）",
        len(positions) - zero_board, len(positions), zero_board,
    )
    primary_present = sum(1 for p in positions if p.primary_board_code)
    primary_board_coverage = {
        "positions_total": len(positions),
        "primary_board_present": primary_present,
        "coverage": (primary_present / len(positions)) if positions else 0.0,
    }
    logger.info(
        "[Holdings] 主驱动板覆盖: %d/%d（coverage=%.3f）",
        primary_present, len(positions), primary_board_coverage["coverage"],
    )
    logger.info(
        "[Holdings] 持仓上下文: %d 只持仓, %d 个板块诉求, %d 个催化剂锚（入口锚 %s）",
        len(positions), len(sector_wishes), len(catalyst_ids), source_counts,
    )
    return HoldingsContext(
        status="normal",
        symbols=symbols,
        positions=positions,
        sector_wishes=sector_wishes,
        catalyst_ids=catalyst_ids,
        entry_source_counts=source_counts,
        primary_board_coverage=primary_board_coverage,
        generated_at=datetime.now(),
    )
