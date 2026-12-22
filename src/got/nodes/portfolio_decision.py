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
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.got.node7.adapter import Phase2InputAdapter
from src.got.node7.allocator import allocate
from src.got.node7.holdings_onboarding import onboard_holdings
from src.got.node7.holdings_review import (
    apply_thesis_states,
    close_orphan_theses,
    load_open_theses,
    resolve_holding_name,
    review_holdings,
    review_holdings_llm_shadow,
)
from src.got.node7.risk import (
    apply_overweight_trim,
    build_risk_plan,
    compute_buy_budget,
    merge_positions,
)
from src.got.node7.selector import (
    select_candidates,
    select_watchlist_candidates,
)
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

# Node 3 弱势资金相位：silent / fading 才计入连续弱势天数。
_WEAK_CAPITAL_PHASES = frozenset({"silent", "fading"})
_PHASE_PATH_TAIL = 5
# 硬止损清仓后的再入场冷却：最近 5 个交易日（含触发日）内不得重新买入。
COOLDOWN_TRADING_DAYS = 5
_COOLDOWN_LOOKBACK_DAYS = 14


def _vf_field(obj: Any, key: str, default: Any = None) -> Any:
    """兼容 Pydantic/dataclass/dict 的只读字段访问。"""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _phase_path_phase(entry: Any) -> str:
    """从相位路径条目（dict/str/对象）提取归一化 phase。"""
    if entry is None:
        return ""
    if isinstance(entry, str):
        return entry.strip().lower()
    raw = _vf_field(entry, "phase", None)
    if raw is None:
        raw = _vf_field(entry, "capital_phase", None)
    return str(raw or "").strip().lower()


def _count_trailing_weak_phases(path: Any) -> int:
    """统计 phase_path 末尾（最近至多 5 条）连续 weak 相位数。"""
    if not isinstance(path, (list, tuple)) or not path:
        return 0
    count = 0
    for entry in reversed(list(path)[-_PHASE_PATH_TAIL:]):
        if _phase_path_phase(entry) in _WEAK_CAPITAL_PHASES:
            count += 1
        else:
            break
    return count


def build_sector_weak_days(capital_context: Any) -> Dict[str, int]:
    """从 Node 3 ``board_capital_state`` 提取板块连续弱势天数映射。

    - 非 silent/fading 相位记为 0；
    - silent/fading：优先统计 ``phase_path`` 末尾连续 weak 条数，缺路径时用
      ``phase_dwell_days``（下限 1）；
    - 同时按 board_code 与 board_name 建索引，键冲突取 max；缺失/异常返回 {}。
    """
    if capital_context is None:
        return {}
    states = _vf_field(capital_context, "board_capital_state", None)
    if not states or not hasattr(states, "items"):
        return {}

    weak_days: Dict[str, int] = {}
    for key, state in states.items():
        if state is None:
            continue
        phase = str(_vf_field(state, "capital_phase", "silent") or "").strip().lower()
        if phase not in _WEAK_CAPITAL_PHASES:
            weak = 0
        else:
            path = _vf_field(state, "phase_path", None)
            if isinstance(path, (list, tuple)) and len(path) > 0:
                weak = _count_trailing_weak_phases(path)
            else:
                try:
                    dwell = int(float(_vf_field(state, "phase_dwell_days", 0) or 0))
                except (TypeError, ValueError):
                    dwell = 0
                weak = max(1, dwell)

        board_code = _vf_field(state, "board_code", None) or key
        board_name = _vf_field(state, "board_name", "")
        for raw_key in (board_code, board_name):
            if raw_key is None:
                continue
            alias = str(raw_key).strip()
            if not alias:
                continue
            prev = weak_days.get(alias)
            weak_days[alias] = weak if prev is None else max(prev, weak)
    return weak_days


def build_catalyst_stale(theses: Any, news_context: Any) -> Dict[str, bool]:
    """标记 thesis 绑定的催化剂事件已不在当日日历中的持仓。

    仅有「日历对象存在且 events 字段可读」时才判定过期；缺日历/缺 events
    一律返回 {}，避免把未知状态误判为 stale。
    """
    if theses is None or news_context is None:
        return {}
    calendar = _vf_field(news_context, "catalyst_calendar", None)
    if calendar is None:
        return {}
    events = _vf_field(calendar, "events", None)
    if events is None:
        return {}
    if isinstance(events, Mapping):
        event_list = list(events.values())
    elif isinstance(events, (list, tuple, set)):
        event_list = list(events)
    else:
        return {}

    active_ids: set[str] = set()
    for event in event_list:
        raw_id = _vf_field(event, "event_id", None)
        if raw_id is None:
            continue
        event_id = str(raw_id).strip()
        if event_id:
            active_ids.add(event_id)

    if isinstance(theses, Mapping):
        thesis_items = list(theses.items())
    else:
        thesis_items = []
        for thesis in theses:
            symbol = _vf_field(thesis, "symbol", None)
            if symbol:
                thesis_items.append((symbol, thesis))

    stale: Dict[str, bool] = {}
    for key, thesis in thesis_items:
        raw_event_id = _vf_field(thesis, "catalyst_event_id", "")
        event_id = str(raw_event_id or "").strip()
        if not event_id or event_id in active_ids:
            continue
        symbol = str(key or _vf_field(thesis, "symbol", "") or "").strip()
        if symbol:
            stale[symbol] = True
    return stale


def _is_cn_trading_day(day: date) -> bool:
    """A 股交易日判断：周末硬跳过；真实日历异常/不可用 fail-open 为交易日。"""
    if day.weekday() >= 5:
        return False
    try:
        from src.core.trading_calendar import is_market_open

        return bool(is_market_open("cn", day))
    except Exception:  # noqa: BLE001 — 日历不可用 fail-open
        return True


def cooldown_cutoff(as_of: date, trading_days: int = COOLDOWN_TRADING_DAYS) -> date:
    """返回 as_of 往前 ``trading_days`` 个交易日的下界（含边界）。"""
    days = max(0, int(trading_days or 0))
    if days == 0:
        return as_of
    current = as_of
    counted = 0
    walked = 0
    while counted < days and walked < 60:
        current -= timedelta(days=1)
        walked += 1
        if _is_cn_trading_day(current):
            counted += 1
    if counted < days:
        return as_of - timedelta(days=days * 2)
    return current


def _decision_is_stop_loss(decision: Any) -> bool:
    if decision is None:
        return False
    if isinstance(decision, Mapping):
        reason_code = decision.get("reason_code")
    else:
        reason_code = getattr(decision, "reason_code", None)
    return str(reason_code or "").strip() == "stop_loss"


def _load_recent_hard_stop_symbols(as_of: date) -> set[str]:
    """查询近 COOLDOWN_TRADING_DAYS 个交易日内有效清仓计划的 symbol。

    仅取 lane=holding_exit 或 execution_mode=immediate，且状态为
    pending/executed/partial（排除 cancelled/expired）。查询失败向上抛，
    由调用方 fail-open。
    """
    cutoff = cooldown_cutoff(as_of)
    query_start = as_of - timedelta(days=_COOLDOWN_LOOKBACK_DAYS)
    from sqlalchemy import or_

    from src.storage import DatabaseManager, TradePlanRecord

    session = DatabaseManager().get_session()
    try:
        rows = (
            session.query(TradePlanRecord)
            .filter(
                TradePlanRecord.plan_date >= query_start,
                TradePlanRecord.plan_date <= as_of,
                or_(
                    TradePlanRecord.lane == "holding_exit",
                    TradePlanRecord.execution_mode == "immediate",
                ),
                TradePlanRecord.execution_status.in_(
                    ("pending", "executed", "partial")
                ),
            )
            .all()
        )
        symbols: set[str] = set()
        for row in rows:
            plan_date = getattr(row, "plan_date", None)
            if plan_date is None:
                continue
            if isinstance(plan_date, datetime):
                plan_date = plan_date.date()
            if not isinstance(plan_date, date):
                date_getter = getattr(plan_date, "date", None)
                if callable(date_getter):
                    try:
                        plan_date = date_getter()
                    except Exception:
                        continue
                else:
                    continue
            if plan_date < cutoff or plan_date > as_of:
                continue
            symbol = str(getattr(row, "symbol", "") or "").strip()
            if symbol:
                symbols.add(symbol)
        return symbols
    finally:
        try:
            session.close()
        except Exception:
            pass


def build_cooldown_symbols(decisions: Any, as_of: date) -> set[str]:
    """当日硬止损 + 近 5 交易日 DB 清仓计划 symbol；DB 异常 fail-open。"""
    cooldown: set[str] = set()
    for decision in decisions or []:
        if not _decision_is_stop_loss(decision):
            continue
        symbol = str(_vf_field(decision, "symbol", "") or "").strip()
        if symbol:
            cooldown.add(symbol)
    try:
        cooldown.update(_load_recent_hard_stop_symbols(as_of))
    except Exception as exc:  # noqa: BLE001 — DB 不可用只保留当日止损，不阻断
        logger.warning("[Phase 2] 近期清仓冷却查询失败（仅使用当日止损）: %s", exc)
    return cooldown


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

        # 权威持仓快照：reconcile / 孤儿 thesis 清理 / 持仓处置共用同一份
        portfolio = self._get_portfolio_snapshot()
        _holdings_dict = {
            p.get("symbol"): p.get("quantity", 0)
            for p in merge_positions(portfolio)
            if p.get("symbol")
        }

        # ── C2b reconcile 接线：pending 计划（plan_date <= as_of）回填执行状态 ──
        try:
            from src.got.decision_plan import reconcile, reconcile_log_lines
            _snapshot_updated_at = (
                portfolio.get("snapshot_updated_at")
                or portfolio.get("updated_at")
                if isinstance(portfolio, dict)
                else None
            )
            _reconciled = reconcile(
                _as_of,
                _holdings_dict,
                snapshot_updated_at=_snapshot_updated_at,
            )
            self._trade_plan_log = reconcile_log_lines(_as_of, _reconciled or [])
        except Exception as _recon_exc:
            logger.warning("[Phase 2] C2b reconcile 失败（不阻断）: %s", _recon_exc)
            try:
                from src.got.decision_plan import reconcile_log_lines
                self._trade_plan_log = reconcile_log_lines(
                    _as_of, [], error=str(_recon_exc)
                )
            except Exception:  # 日志行生成也失败：放弃留痕，绝不阻断主流程
                self._trade_plan_log = []

        # 孤儿 thesis 清理：快照可靠时关闭已不在持仓（或数量<=0）的 open thesis；
        # snapshot_error 回退快照不可信，跳过避免误关。失败只进 warnings 不阻断。
        _orphan_warnings: List[str] = []
        if portfolio.get("default_cash_reason") != "snapshot_error":
            try:
                _active_symbols: set[str] = set()
                for _pos in merge_positions(portfolio):
                    _sym = _pos.get("symbol")
                    if not _sym:
                        continue
                    try:
                        _qty = float(_pos.get("quantity") or 0)
                    except (TypeError, ValueError):
                        _qty = 0.0
                    if _qty > 0:
                        _active_symbols.add(_sym)
                _orphan_result = close_orphan_theses(_active_symbols, _as_of) or {}
                _orphan_errors = list(_orphan_result.get("errors") or [])
                if _orphan_errors:
                    _orphan_warnings.append(
                        f"⚠️ 孤儿持仓论点清理失败：{len(_orphan_errors)} 条"
                        f"（{_orphan_errors[0]}）"
                    )
                    logger.warning("[Phase 2] 孤儿持仓论点清理失败：%s", _orphan_errors)
            except Exception as _orphan_exc:  # noqa: BLE001 — 清理失败绝不阻断
                _orphan_warnings.append(f"⚠️ 孤儿持仓论点清理异常：{_orphan_exc}")
                logger.warning("[Phase 2] 孤儿持仓论点清理异常（已忽略）: %s", _orphan_exc)

        # 持仓入库建档 Agent：为无 open thesis 或主驱动板缺失/失配的持仓补档。
        # 必须在 load_open_theses / Phase2InputAdapter.from_contexts 之前，新建档的
        # 主/辅驱动板才能立即进入 adapter 的 holding_board_cards 与 review_holdings；
        # 建档失败仅 warning，绝不阻断 Phase 2。
        try:
            _onboarding_result = onboard_holdings(
                portfolio,
                as_of=_as_of,
                unified_context=unified_context,
                sector_context=sector_context,
                capital_context=capital_context,
                news_context=news_context,
            )
            _onboarding_errors = list(
                (_onboarding_result or {}).get("errors") or []
            )
            if _onboarding_errors:
                logger.warning(
                    "[Phase 2] 持仓入库建档部分失败（已忽略）: %s",
                    _onboarding_errors,
                )
        except Exception as _onboard_exc:  # noqa: BLE001 — 建档失败绝不阻断
            logger.warning(
                "[Phase 2] 持仓入库建档失败（已忽略）: %s", _onboard_exc
            )

        # Step 1: 隔离输入（含持仓驱动板证据）+ 风险约束
        # thesis 先于 adapter 加载：主/辅驱动板证据需要 thesis 锚点
        theses = load_open_theses(
            {p.get("symbol") for p in merge_positions(portfolio)}
        )
        inputs = Phase2InputAdapter.from_contexts(
            unified_context,
            sector_context,
            _as_of,
            holdings=portfolio,
            theses=theses,
            news_context=news_context,
        )
        risk = build_risk_plan(unified_context, portfolio, as_of=_as_of)

        # Step 2: 确定性持仓处置（含四态 thesis 锚）
        try:
            sector_weak_days = build_sector_weak_days(capital_context)
        except Exception as _weak_exc:  # noqa: BLE001 — 新供数失败不阻断
            logger.warning(
                "[Phase 2] 板块连续弱势天数提取失败（已忽略）: %s", _weak_exc
            )
            sector_weak_days = {}
        try:
            catalyst_stale = build_catalyst_stale(theses, news_context)
        except Exception as _stale_exc:  # noqa: BLE001 — 新供数失败不阻断
            logger.warning(
                "[Phase 2] 催化剂过期标记提取失败（已忽略）: %s", _stale_exc
            )
            catalyst_stale = {}

        review_extra: Dict[str, Any] = {}
        _board_cards = getattr(inputs, "holding_board_cards", None)
        if _board_cards:
            review_extra["holding_board_cards"] = _board_cards
        decisions = review_holdings(
            portfolio,
            inputs.watch_alerts,
            risk.stop_loss_threshold,
            theses,
            name_resolver=self._resolve_holding_name,
            as_of=_as_of,
            sector_weak_days=sector_weak_days,
            catalyst_stale=catalyst_stale,
            **review_extra,
        )
        try:
            _trimmed = apply_overweight_trim(decisions, risk)
            if _trimmed is not None:
                decisions = _trimmed
        except Exception as _trim_exc:  # noqa: BLE001 — 超配渐减失败不阻断
            logger.warning(
                "[Phase 2] 超配渐减应用失败（保留原处置，已忽略）: %s", _trim_exc
            )

        # Step 3: 预算 + 板块容量中军粗选
        buy_budget = compute_buy_budget(risk)
        held = {
            p.get("symbol") for p in merge_positions(portfolio) if p.get("symbol")
        }
        cooldown_symbols = build_cooldown_symbols(decisions, _as_of)
        candidates = select_candidates(
            inputs, held, buy_budget, cooldown_symbols=cooldown_symbols
        )
        board_meta = {b.board_code: b for b in inputs.actionable_boards}
        frozen_candidates = (
            select_watchlist_candidates(
                inputs,
                held,
                max_new_positions=5,
                cooldown_symbols=cooldown_symbols,
            )
            if buy_budget <= 0
            else []
        )
        board_rank_map = {
            b.board_code: (b.selection_rank if b.selection_rank is not None else idx)
            for idx, b in enumerate(inputs.actionable_boards, start=1)
        }
        frozen_watchlist = []
        for candidate in frozen_candidates:
            ref_price: Optional[float] = None
            try:
                raw_price = self._get_realtime_price(candidate.symbol)
                if raw_price is not None and float(raw_price) > 0:
                    ref_price = round(float(raw_price), 2)
            except Exception:  # noqa: BLE001 — 只读观察池价格获取失败不阻断
                ref_price = None
            theoretical_stop_loss = (
                round(ref_price * (1.0 + float(risk.stop_loss_threshold)), 2)
                if ref_price is not None and ref_price > 0
                else None
            )
            frozen_watchlist.append(
                {
                    "symbol": candidate.symbol,
                    "name": candidate.name,
                    "board_code": candidate.board_code,
                    "board_name": candidate.board_name,
                    "board_rank": board_rank_map.get(candidate.board_code),
                    "avg_amt_20d": candidate.avg_amt_20d,
                    "rank_in_board": candidate.rank_in_board,
                    "ref_price": ref_price,
                    "theoretical_stop_loss": theoretical_stop_loss,
                    "executable": False,
                }
            )

        # Step 4: 等权配仓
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
            frozen_watchlist_count=len(frozen_candidates),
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
                    "primary_board_code": _cand.board_code,
                    "secondary_driver_codes": [],
                }
            )

        thesis_result = apply_thesis_states(decisions, buy_entries, _as_of)
        thesis_errors = list(thesis_result.get("errors") or [])

        # Step 6: LLM 持仓复核影子（只记录，不改变决策；任何失败均不阻断）
        try:
            shadow = await asyncio.to_thread(
                review_holdings_llm_shadow,
                decisions,
                risk.regime,
                holding_board_cards=getattr(inputs, "holding_board_cards", None),
            )
        except Exception as _llm_exc:  # noqa: BLE001 — 影子路径绝不阻断
            logger.warning("[Phase 2] LLM 持仓复核影子失败（已忽略）: %s", _llm_exc)
            shadow = None

        warnings = list(result.warnings)
        warnings.extend(_orphan_warnings)
        if thesis_errors:
            warnings.append(
                f"⚠️ 持仓论点四态写入失败：{len(thesis_errors)} 条（{thesis_errors[0]}）"
            )
            logger.warning("[Phase 2] thesis 四态写入失败：%s", thesis_errors)

        holdings_board_columns = [
            {
                "symbol": str(getattr(item, "symbol", "") or ""),
                "name": str(getattr(item, "name", "") or ""),
                "alert_level": str(getattr(item, "alert_level", "") or ""),
                "action": str(getattr(item, "action", "") or ""),
                "reason_code": str(getattr(item, "reason_code", "") or ""),
                "primary_board_code": str(
                    getattr(item, "primary_board_code", "") or ""
                ),
                "primary_board_name": str(
                    getattr(item, "primary_board_name", "") or ""
                ),
                "primary_board_status": str(
                    getattr(item, "primary_board_status", "") or "unknown_primary"
                ),
                "l2_text": str(getattr(item, "l2_text", "") or ""),
                "l3_text": str(getattr(item, "l3_text", "") or ""),
            }
            for item in decisions
        ]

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
            holdings_board_columns=holdings_board_columns,
            frozen_buy_watchlist=frozen_watchlist,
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
