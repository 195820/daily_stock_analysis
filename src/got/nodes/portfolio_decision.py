# -*- coding: utf-8 -*-
"""Phase 2 / Node 7 v2.0：薄壳编排层。

职责只剩「取数 → 调五个冻结的原语模块 → 组装 PortfolioDecision → 落 trade_plans」：

1. ``node7.adapter.Phase2InputAdapter``：唯一允许读 Node 1–5 原始字段的隔离层；
2. ``node7.risk.build_risk_plan`` / ``compute_buy_budget``：约束与预算；
3. ``node7.holdings_review``：确定性持仓处置 + 四态 thesis + LLM 复核影子；
4. ``node7.selector.select_candidates``：板块容量中军粗选；
5. ``node7.allocator.allocate``：等权整手配仓与最小下游投影。

本文件不含任何评分、LLM 板块仲裁、埋伏/轮动/拥挤/分道预算逻辑；
旧版实现已删除，算法细节见上述模块。
"""

import asyncio
import json
import logging
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from src.got.node7.adapter import Phase2InputAdapter
from src.got.node7.allocator import allocate
from src.got.node7.holdings_review import (
    apply_thesis_states,
    load_open_theses,
    resolve_holding_name,
    review_holdings,
    review_holdings_llm_shadow,
)
from src.got.node7.risk import build_risk_plan, compute_buy_budget, merge_positions
from src.got.node7.selector import select_candidates
from src.got.schemas import (
    CapitalContext,
    DataQuality,
    MarketContext,
    NewsContext,
    PortfolioDecision,
    SectorContext,
    SentimentContext,
    UnifiedContext,
)

logger = logging.getLogger(__name__)

# Phase 2 空账户/无资金快照的演示预算：仅在“无任何持仓且权益/现金<=0”时启用，
# 有持仓但权益异常仍走 fail-open 告警，绝不用默认资金覆盖真实持仓。
DEFAULT_ACCOUNT_CASH = 100_000.0
DEFAULT_CASH_NOTE = "账户无持仓且资金<=0，使用默认资金 10 万元"


class PortfolioDecisionNode:
    """Phase 2 统一决策节点（v2.0 薄壳）。"""

    def __init__(self, use_mock: bool = False, got_runtime=None):
        self.use_mock = use_mock
        self.got_runtime = got_runtime
        # 归档业务日：run(as_of=...) 写入，供归档/快照与 business day 对齐。
        self._as_of: Optional[date] = None
        # 决策编排层日志（reconcile + assemble 返回的人读行）。
        self._trade_plan_log: List[str] = []

    # ── 兼容辅助（下游/测试仍引用）──

    @staticmethod
    def _all_positions(portfolio: Dict[str, Any]) -> List[Dict[str, Any]]:
        """全账户 positions 合并视图；语义见 ``node7.risk.merge_positions``。"""
        return merge_positions(portfolio)

    @staticmethod
    def _resolve_holding_name(symbol: str, raw_name: Any) -> str:
        """持仓名展示兜底；语义见 ``node7.holdings_review.resolve_holding_name``。"""
        return resolve_holding_name(symbol, raw_name)

    @staticmethod
    def _atomic_write_json(path: Path, record: Any) -> None:
        """原子写 JSON（tmp + os.replace），中断不留半截文件。"""
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _get_portfolio_snapshot(self) -> Dict[str, Any]:
        """获取当前持仓快照。

        默认资金只用于“无任何持仓 + 权益/现金<=0”的空账户演示场景；
        若存在持仓但权益异常，保持原快照交给 ``build_risk_plan`` 告警，
        不用默认资金掩盖真实账户。
        """

        def _default(reason: str) -> Dict[str, Any]:
            logger.info("[Phase 2] %s（%s）", DEFAULT_CASH_NOTE, reason)
            return {
                "total_equity": DEFAULT_ACCOUNT_CASH,
                "total_market_value": 0.0,
                "total_cash": DEFAULT_ACCOUNT_CASH,
                "accounts": [],
                "default_cash": True,
                "default_cash_note": DEFAULT_CASH_NOTE,
                "default_cash_reason": reason,
            }

        try:
            from src.services.portfolio_service import PortfolioService

            service = PortfolioService()
            snapshot = service.get_portfolio_snapshot()
            raw_accounts = snapshot.get("accounts") or []
            accounts = (
                raw_accounts
                if isinstance(raw_accounts, (list, tuple))
                else []
            )
            has_positions = any(
                isinstance(account, dict) and bool(account.get("positions"))
                for account in accounts
            )
            try:
                total_equity = float(snapshot.get("total_equity") or 0.0)
            except (TypeError, ValueError):
                total_equity = 0.0
            try:
                total_cash = float(snapshot.get("total_cash") or 0.0)
            except (TypeError, ValueError):
                total_cash = 0.0

            if not has_positions and (
                not accounts or total_equity <= 0.0 or total_cash <= 0.0
            ):
                return _default("no_positions_nonpositive_equity_or_cash")

            return snapshot
        except Exception as e:
            logger.warning(f"[Phase 2] 获取持仓失败，使用默认资金: {e}")
            return _default("snapshot_error")

    def _get_realtime_price(self, symbol: str) -> float:
        """获取实时价格（mootdx TCP → 腾讯降级）"""
        try:
            from data_provider.base import DataFetcherManager
            manager = DataFetcherManager()
            quote = manager.get_realtime_quote(symbol)
            if quote and quote.price > 0:
                return quote.price
        except Exception as e:
            logger.debug(f"[Phase 2] 获取 {symbol} 价格失败: {e}")
        return 0.0

    # ── 主入口 ──

    async def run(
        self,
        unified_context: UnifiedContext,
        market_context: MarketContext,
        sector_context: SectorContext,
        capital_context: CapitalContext,
        news_context: NewsContext,
        sentiment_context: SentimentContext,
        bar_complete: bool = True,
        as_of: Optional[date] = None,
        semantic_relations: Optional[dict] = None,
    ) -> PortfolioDecision:
        """统一决策流水线（签名与旧版保持一致）。

        Args:
            unified_context: Phase 1 聚合输出（仅 adapter 读取；shell 只取 family 映射）。
            market_context / capital_context / news_context / sentiment_context:
                保留签名兼容，v2.0 不直接消费。
            sector_context: 提供 defensive_supply（adapter 提取）。
            bar_complete: 日线是否完整，用于 ``intraday_snapshot`` 标记。
            as_of: 归档业务日（缺省 = date.today()）。
            semantic_relations: 旧版 A6 内存关系，保留签名；v2.0 不消费。

        Returns:
            PortfolioDecision: 交易建议 + 确定性 reasoning。
        """
        logger.info("[Phase 2] 开始统一决策")
        _as_of = as_of or date.today()
        self._as_of = _as_of
        self._trade_plan_log = []
        _prev_date = None

        # ── C2b reconcile 接线：昨日 pending 计划回填执行状态（行为逐字节不变）──
        try:
            from src.got.decision_plan import reconcile, reconcile_log_lines
            import exchange_calendars as xcals
            _cal = xcals.get_calendar("XSHG")
            _session = _cal.date_to_session(pd.Timestamp(_as_of), direction="previous")
            _prev_date = _cal.previous_session(_session).date()
            _holdings_snapshot = self._get_portfolio_snapshot()
            _holdings_dict = {}
            for _acct in (_holdings_snapshot.get("accounts") or []):
                for _pos in (_acct.get("positions") or []):
                    _sym = _pos.get("symbol")
                    if _sym:
                        _holdings_dict[_sym] = _pos.get("quantity", 0)
            _reconciled = reconcile(_prev_date, _holdings_dict)
            self._trade_plan_log = reconcile_log_lines(_prev_date, _reconciled or [])
        except Exception as _recon_exc:
            logger.warning("[Phase 2] C2b reconcile 失败（不阻断）: %s", _recon_exc)
            try:
                from src.got.decision_plan import reconcile_log_lines
                self._trade_plan_log = reconcile_log_lines(
                    _prev_date or _as_of, [], error=str(_recon_exc)
                )
            except Exception:  # 日志行生成也失败：放弃留痕，绝不阻断主流程
                self._trade_plan_log = []

        portfolio = self._get_portfolio_snapshot()

        # Step 1: 隔离输入 + 风险约束
        inputs = Phase2InputAdapter.from_contexts(unified_context, sector_context, _as_of)
        risk = build_risk_plan(unified_context, portfolio)

        # Step 2: 确定性持仓处置（含四态 thesis 锚）
        theses = load_open_theses(
            {p.get("symbol") for p in merge_positions(portfolio)}
        )
        decisions = review_holdings(
            portfolio,
            inputs.watch_alerts,
            risk.stop_loss_threshold,
            theses,
            name_resolver=self._resolve_holding_name,
        )

        # Step 3: 预算 + 板块容量中军粗选
        buy_budget = compute_buy_budget(risk)
        held = {
            p.get("symbol") for p in merge_positions(portfolio) if p.get("symbol")
        }
        candidates = select_candidates(inputs, held, buy_budget)

        # Step 4: 等权配仓
        board_meta = {b.board_code: b for b in inputs.actionable_boards}
        result = allocate(
            risk,
            decisions,
            candidates,
            portfolio,
            buy_budget,
            self._get_realtime_price,
            _as_of,
            board_meta,
            bar_complete=bar_complete,
        )

        # Step 5: thesis 四态落库 + 当日买入锚
        candidate_by_symbol = {c.symbol: c for c in candidates}
        frame_group_map: Dict[str, str] = {}
        for _intel in (getattr(unified_context, "confirmed_sectors", None) or []):
            if isinstance(_intel, dict):
                _name = _intel.get("sector_name") or ""
                _family = _intel.get("frame_group")
            else:
                _name = getattr(_intel, "sector_name", "") or ""
                _family = getattr(_intel, "frame_group", None)
            if _name and _family:
                frame_group_map[_name] = _family

        buy_entries: List[Dict[str, Any]] = []
        for _alloc in result.allocations:
            if _alloc.action != "buy":
                continue
            _cand = candidate_by_symbol.get(_alloc.symbol)
            if _cand is None:
                continue
            _sector_name = _cand.board_name
            _price_range = getattr(_alloc, "price_range", None) or (0.0, 0.0)
            buy_entries.append(
                {
                    "symbol": _alloc.symbol,
                    "name": _cand.name,
                    "sector_name": _sector_name,
                    "family_name": frame_group_map.get(_sector_name) or _sector_name,
                    "entry_price": _price_range[0],
                    "composite_at_entry": 50.0,
                    "catalyst_event_id": None,
                }
            )

        thesis_result = apply_thesis_states(decisions, buy_entries, _as_of)
        thesis_errors = list(thesis_result.get("errors") or [])

        # Step 6: LLM 持仓复核影子（只记录，不改变决策；任何失败均不阻断）
        try:
            shadow = await asyncio.to_thread(
                review_holdings_llm_shadow, decisions, risk.regime
            )
        except Exception as _llm_exc:  # noqa: BLE001 — 影子路径绝不阻断
            logger.warning("[Phase 2] LLM 持仓复核影子失败（已忽略）: %s", _llm_exc)
            shadow = None

        warnings = list(result.warnings)
        if thesis_errors:
            warnings.append(
                f"⚠️ 持仓论点四态写入失败：{len(thesis_errors)} 条（{thesis_errors[0]}）"
            )
            logger.warning("[Phase 2] thesis 四态写入失败：%s", thesis_errors)

        decision = PortfolioDecision(
            status="partial" if thesis_errors else "normal",
            risk_assessment=risk.assessment,
            unified_scoring=result.unified_scoring,
            allocation=result.allocations,
            summary=result.summary,
            warnings=warnings,
            reasoning=result.reasoning,
            rotation_signals=[],
            crowding_warnings=[],
            ambush_exit_signals=[],
            mainline_endurance=[],
            sector_exposure_binding={
                "position_limit": round(risk.assessment.position_limit, 4),
                "buy_allocation_count": sum(
                    1 for a in result.allocations if a.action == "buy"
                ),
                "note": "Node 7 v2.0 等权配仓；无板块暴露绑定",
            },
            data_quality=DataQuality(),
            holdings_llm_review_shadow=shadow,
        )

        # ── C2b assemble 接线：allocation → trade_plans（行为逐字节不变）──
        try:
            from src.got.decision_plan import assemble, assemble_log_lines
            _written = assemble(decision, unified_context, _as_of)
            self._trade_plan_log += assemble_log_lines(_written or [])
        except Exception as _asm_exc:
            logger.warning("[Phase 2] C2b assemble 失败（不阻断）: %s", _asm_exc)
            try:
                from src.got.decision_plan import assemble_log_lines
                self._trade_plan_log += assemble_log_lines([], error=str(_asm_exc))
            except Exception:  # 日志行生成也失败：放弃留痕，绝不阻断主流程
                pass

        # 决策编排层结果回填（Pydantic v2 模型可变，后置 mutation）。
        try:
            decision.trade_plan_log = list(self._trade_plan_log)
        except Exception as _log_exc:  # 留痕失败不影响决策返回
            logger.warning("[Phase 2] trade_plan_log 回填失败（已忽略）: %s", _log_exc)

        logger.info(
            "[Phase 2] 完成 — 交易建议: %d 条, 状态: %s",
            len(result.allocations),
            decision.status,
        )
        return decision
