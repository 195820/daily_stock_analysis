"""
Node 3: 资金面分析节点（实时版）

职责：追踪盘中实时资金流向，为其他节点提供辅助验证信号。

设计理念：
- 实时维度：板块资金流（单维口径）
  （DDE 大单净流入维度随东财 push2 整域封锁长期失效，缺陷③A 已摘除；
   北向资金 2026-12-08 起物理摘除死链——2024-08 停披后接口恒返回全 0/NaN）
- 降级机制：同花顺行业/概念分页完整性门禁 → 显式 degraded_* 状态（禁止伪 normal）
- 盘中 T+0：概念/行业资金流为盘中实时数据
- v2.0 观测引擎：`GOT_NODE3_GAME_ENGINE=1`（缺省）时按 314 `board_code` 产出
  `board_capital_state` / `migration_summary` / `holdings_capital_alerts`，
  旧 `institutional_score` 链路逐字节保留（可 `=0` 一键回滚与异常兜底）。

数据源：
- 板块资金流: akshare stock_fund_flow_concept/industry("即时") — 实时概念/行业净流入
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import date, datetime
from typing import Any, Optional

from data_provider.base import DataFetcherManager
from src.got.capital_flow_metrics import compute_flow_block, is_capital_channel
from src.got.indicators import clip
from src.got.schemas import (
    BoardCapitalState,
    CapitalContext,
    CapitalEvidence,
    DataQuality,
    MarketContext,
    SectorContext,
)

logger = logging.getLogger(__name__)


# =============================================================================
# 常量配置
# =============================================================================

# 维度权重（缺陷③A：DDE 已摘除；2026-12-08 北向死链物理摘除 → 有效维度仅 sector_flow 一维）
# 单维权重视为 1.0：下游归一化后仍等于原始板块资金流分数。
DIMENSION_WEIGHTS: dict[str, float] = {
    "sector_flow": 1.0,
}

# 维度中文名称
DIMENSION_LABELS: dict[str, str] = {
    "sector_flow": "板块资金流",
}

# 同花顺分页完整性门禁（2026-12-08 P0：实测行业 50/90 行丢页、概念首测 NoneType）
_THS_INDUSTRY_MIN_ROWS = 80
_THS_CONCEPT_MIN_ROWS = 300
_THS_MAX_ATTEMPTS = 3

# 态度判定阈值
_BULLISH_THRESHOLD = 0.3
_BEARISH_THRESHOLD = -0.3

# 板块资金流评分参数（Top N / 权重 / 归一化尺度）唯一真源：
# src/got/capital_flow_metrics.py（CONCEPT_TOP_N / CONCEPT_WEIGHT / ...）


# =============================================================================
# 数据新鲜度验证（Phase 6）
# =============================================================================


# C2（批次 C）：新鲜度检查收为全局唯一权威实现（src/got/data_freshness.py），本节点
# 直接复用别名——禁第二套口径。原模块级函数体已搬至该工具（并扩识别英文 date 列）。
from src.got.data_freshness import check_data_freshness as _validate_data_freshness


class CapitalAnalysisNode:
    """资金面分析节点（GOT Node 3，实时版）"""

    def __init__(self, use_mock: bool = True, got_runtime=None):
        self.use_mock = use_mock
        self.got_runtime = got_runtime
        self._fetcher_manager: Optional[DataFetcherManager] = None

    @property
    def fetcher(self) -> DataFetcherManager:
        """懒加载 DataFetcherManager（首次使用时创建）。"""
        if self._fetcher_manager is None:
            self._fetcher_manager = DataFetcherManager()
        return self._fetcher_manager

    async def run(
        self,
        market_context: MarketContext,
        sector_context: SectorContext,
        holdings=None,
    ) -> CapitalContext:
        """执行资金面分析。

        流程：并发获取维度数据 → 逐维度评分 → 加权聚合 → 位置轴供数 → 规则 reasoning

        holdings: H1 持仓上下文（None=无持仓诉求）。仅用于产出 `holdings_flow_index`
        （持仓板块资金流三级别名匹配留痕），**不改** institutional_score 计算。
        """
        if self.use_mock:
            logger.info("[Node 3] 使用 mock 数据")
            return self._mock_output()

        logger.info("[Node 3] 开始实时资金面分析...")

        quality = DataQuality()

        try:
            # Step 1: 并发获取 3 维度数据
            raw_data = await self._fetch_all_dimensions(quality)

            # Step 2: 逐维度评分 + 加权聚合
            result = self._calculate_institutional_score(raw_data, quality, sector_context)

            # Step 2.5（H1 持仓供数）：持仓板块资金流索引留痕。
            # 持仓股无 DDE（非问财候选），板块资金流是唯一可用资金维；此处把「哪些持仓板块
            # 拿到了资金数据、用哪个别名键命中」显式记下，Phase 2 据此把缺失维降维而非静默吞 0。
            try:
                result.evidence.holdings_flow_index = self._build_holdings_flow_index(
                    result.evidence.sector_flow, holdings,
                )
            except Exception as exc:  # noqa: BLE001 — 供数留痕失败不阻断 Node 3
                logger.warning("[Node 3] holdings_flow_index 构建失败（已忽略）: %s", exc)

            # Step 2.6（位置轴）：三类资金个股级净进出（杠杆/机构/游资/大宗）。
            # 纯证据层：不进 institutional_score，板块归属由 Phase 2 用候选/持仓 sector join。
            # v2.0：传入 sector_context → 优先用供数快照的 314 板 stock_boards 聚合，
            # 避免 CSV 名称映射损耗（口径统一到 board_code）。
            try:
                result.evidence.position = await self._fetch_position(sector_context)
            except Exception as exc:  # noqa: BLE001 — 位置轴失败不阻断 Node 3
                logger.warning("[Node 3] position 构建失败（已忽略）: %s", exc)

            # Step 2.7（v2.0 观测引擎）：314 board_code 资金状态机 + 迁徙摘要 + 持仓告警。
            # 默认开启（GOT_NODE3_GAME_ENGINE=1）；异常/关闭时旧链路逐字节保留。
            result = self._apply_game_engine(
                result, sector_context, holdings, market_context=market_context
            )

            # Step 3: 判定失败
            if result.status == "failed":
                logger.warning(f"[Node 3] 数据不足，分析失败: {result.missing_dimensions}")
                return result

            # Step 4: 规则 reasoning（Node 3 当前零 LLM 调用，`_fallback_reasoning` 即生产路径）
            result.reasoning = self._fallback_reasoning(result)

            logger.info(
                f"[Node 3] 完成 — "
                f"态度: {result.institutional_attitude} "
                f"评分: {result.institutional_score:.3f} "
                f"缺失: {result.missing_dimensions}"
            )
            return result

        except Exception as e:
            logger.error(f"[Node 3] 资金面分析失败: {e}", exc_info=True)
            raise

    # =================================================================
    # 数据获取
    # =================================================================

    async def _fetch_all_dimensions(
        self, quality: DataQuality,
    ) -> dict[str, Any]:
        """获取可用维度数据（2026-12-08 北向死链已物理摘除，仅剩板块资金流）。"""
        results: dict[str, Any] = {}
        try:
            results["sector_flow"] = await self._fetch_sector_fund_flow(quality)
        except Exception as exc:  # noqa: BLE001 — 单维失败走旧 failed 逻辑
            logger.warning(f"[Node 3] {DIMENSION_LABELS['sector_flow']} 获取失败: {exc}")
            results["sector_flow"] = None
        return results

    async def _fetch_sector_fund_flow(self, quality: DataQuality) -> Optional[dict]:
        """获取概念 + 行业板块实时资金流（带分页完整性门禁）。

        2026-12-08 P0：
        - 行业表 <80 行 或 概念表 <300 行 → 判定分页截断，指数退避重试（0.5/1/2s，最多 3 次）；
        - 单侧通过、另一侧失败 → 保留通过侧数据，gates 标记真实降级状态；
        - 两侧均失败 → 返回 None（沿用旧 `failed` 逻辑，不进评分）。
        """
        def _fetch_side(fetch_fn, label: str, min_rows: int):
            df = None
            attempts = 0
            for attempt in range(_THS_MAX_ATTEMPTS):
                attempts = attempt + 1
                try:
                    df = fetch_fn()
                except Exception as exc:  # noqa: BLE001 — 单次失败继续退避重试
                    logger.warning(
                        f"[Node 3] 同花顺{label}资金流第 {attempts} 次获取失败: {exc}"
                    )
                    df = None
                rows = 0 if df is None else int(len(df))
                if rows >= min_rows:
                    return df, True, attempts, rows
                if attempt < _THS_MAX_ATTEMPTS - 1:
                    time.sleep(0.5 * (2 ** attempt))
            rows = 0 if df is None else int(len(df))
            logger.warning(
                f"[Node 3] 同花顺{label}资金流分页不完整: {rows} 行 < {min_rows} 行"
                f"（已重试 {attempts} 次）"
            )
            return df, False, attempts, rows

        def _fetch():
            concept_df, concept_ok, concept_attempts, concept_rows = _fetch_side(
                self.fetcher.get_sector_fund_flow_concept,
                "概念",
                _THS_CONCEPT_MIN_ROWS,
            )
            industry_df, industry_ok, industry_attempts, industry_rows = _fetch_side(
                self.fetcher.get_sector_fund_flow_industry,
                "行业",
                _THS_INDUSTRY_MIN_ROWS,
            )

            if not concept_ok and not industry_ok:
                return None

            return {
                "concept": concept_df,
                "industry": industry_df,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "gates": {
                    "industry_rows": industry_rows,
                    "concept_rows": concept_rows,
                    "industry_ok": bool(industry_ok),
                    "concept_ok": bool(concept_ok),
                    "attempts": {
                        "industry": industry_attempts,
                        "concept": concept_attempts,
                    },
                    # 残缺日禁止写入 zscore_20d 历史基准序列（P0 止损）
                    "zscore_blocked": not (industry_ok and concept_ok),
                },
            }

        return await asyncio.to_thread(_fetch)

    async def _fetch_position(
        self, sector_context: Optional[SectorContext] = None,
    ) -> Optional[dict]:
        """三类资金位置（杠杆/机构/游资/大宗），个股级。

        `GOT_NODE3_POSITION_ENABLED=0` 关闭；任一源失败只降级该类型。
        v2.0：优先用供数快照（`sector_context.defensive_supply`）的
        stock→board_code 归属聚合，避免 CSV 名称映射损耗；快照缺失时回退
        `load_board_map()`（磁盘缓存 `use_cache=True`）。
        """
        if os.getenv("GOT_NODE3_POSITION_ENABLED", "1") != "1":
            return None

        supply = self._resolve_supply(sector_context)
        stock_boards = self._build_stock_boards(supply)

        def _fetch():
            import akshare as ak

            from src.got.capital_position import compute_position_block
            from src.got.node3.margin_cache import load_sse_margin

            def _billboard():
                import efinance as ef
                return ef.stock.get_daily_billboard()

            def _institution(ymd: str):
                return ak.stock_lhb_jgmmtj_em(start_date=ymd, end_date=ymd)

            def _block_trade(ymd: str):
                return ak.stock_dzjy_mrtj(start_date=ymd, end_date=ymd)

            return compute_position_block(
                datetime.now().date(),
                # SSE 两融走 T-1 本地缓存（零 60s 阻塞），SZSE 仍 inline
                fetch_margin=True,
                fetch_billboard=_billboard,
                fetch_institution=_institution,
                fetch_block_trade=_block_trade,
                # 供数快照自带 314 口径 stock_boards → 截断前按 board_code 全量聚合；
                # 快照缺失时回退 CSV 名称映射（load_board_map，磁盘缓存）
                use_board_map=stock_boards is None,
                stock_boards=stock_boards,
                sse_margin_loader=load_sse_margin,
            )

        try:
            return await asyncio.to_thread(_fetch)
        except Exception as exc:  # noqa: BLE001 — 位置轴失败不阻断 Node 3
            logger.warning(f"[Node 3 位置] 获取失败（已忽略）: {exc}")
            return None

    # =================================================================
    # 评分计算
    # =================================================================

    def _calculate_institutional_score(
        self,
        raw_data: dict[str, Any],
        quality: DataQuality,
        sector_context: Optional[SectorContext] = None,
    ) -> CapitalContext:
        """综合机构态度评分（-1 ~ 1），支持降级模式。"""
        evidence = CapitalEvidence()
        available_scores: list[float] = []
        available_weights: list[float] = []
        missing_dimensions: list[str] = []

        # --- 维度 1：板块资金流（唯一有效维度）---
        sf_score = self._score_sector_flow(raw_data.get("sector_flow"), sector_context)
        gate_status = ""
        if sf_score is not None:
            score, ev_dict = sf_score
            evidence.sector_flow = ev_dict
            available_scores.append(score)
            available_weights.append(DIMENSION_WEIGHTS["sector_flow"])
            quality.available_fields.append("sector_flow")
            # 同花顺分页门禁 → 显式降级状态（禁止残缺日伪 normal）
            gates = ev_dict.get("gates") or {}
            if gates.get("industry_ok") and not gates.get("concept_ok"):
                gate_status = "degraded_industry_only"
            elif gates.get("concept_ok") and not gates.get("industry_ok"):
                gate_status = "degraded_concept_only"
        else:
            missing_dimensions.append(DIMENSION_LABELS["sector_flow"])
            quality.fetch_failed_fields.append("sector_flow")

        # === 降级处理 ===
        if not available_scores:
            return CapitalContext(
                status="failed",
                institutional_attitude="neutral",
                institutional_score=0.0,
                evidence=evidence,
                missing_dimensions=missing_dimensions,
                reasoning="所有资金流维度数据均不可用",
                data_quality=quality,
            )

        # 权重归一化
        total_weight = sum(available_weights)
        institutional_score = sum(
            s * w / total_weight for s, w in zip(available_scores, available_weights)
        )
        institutional_score = clip(institutional_score, -1.0, 1.0)

        # 缺陷③A 诚实标注：机构态度仅由单一可用维度支撑时置位
        # （DDE 摘除 + 北向死链摘除后，sector_flow 可用即单维口径）
        # 原 `confidence_multiplier = 可用维度数 / 有效维度总数` 已于 2026-10-14 删除
        # （backlog §1.J 二）：分母已被推到 1，取值恒为 1.0/0.0，不携带信息量；
        # 降级程度统一由 status + single_dimension 承载。
        single_dimension = len(available_scores) == 1

        # 态度判定
        if institutional_score > _BULLISH_THRESHOLD:
            attitude = "bullish"
        elif institutional_score < _BEARISH_THRESHOLD:
            attitude = "bearish"
        else:
            attitude = "neutral"

        status = gate_status or ("degraded" if missing_dimensions else "normal")

        return CapitalContext(
            status=status,
            institutional_attitude=attitude,
            institutional_score=round(institutional_score, 4),
            single_dimension=single_dimension,
            evidence=evidence,
            missing_dimensions=missing_dimensions,
            data_quality=quality,
        )

    # =================================================================
    # v2.0 观测引擎（314 board_code 资金状态机）
    # =================================================================

    @staticmethod
    def _resolve_supply(sector_context: Optional[SectorContext]) -> Optional[dict]:
        """解析防御供数快照：优先 Node 2 内存挂载，其次按日期读盘（缓存快照）。"""
        supply = (
            getattr(sector_context, "defensive_supply", None)
            if sector_context is not None
            else None
        )
        if supply:
            return supply if isinstance(supply, dict) else supply.to_dict()
        try:
            from src.got.node2.defensive_supply import load_supply_snapshot

            supply_date = (
                os.getenv("GOT_NODE3_SUPPLY_DATE")
                or os.getenv("GOT_DEFENSIVE_SUPPLY_DATE")
                or date.today()
            )
            snapshot = load_supply_snapshot(supply_date)
        except Exception as exc:  # noqa: BLE001 — 供数旁路失败不得击穿 Node 3
            logger.warning("[Node 3 v2] 供数快照读取失败（已忽略）: %s", exc)
            return None
        return snapshot.to_dict() if snapshot is not None else None

    @staticmethod
    def _build_stock_boards(supply: Optional[dict]) -> Optional[dict]:
        """供数快照 → `{stock_code: [board_code, ...]}`（Node 2 314 词表口径）。

        供数快照的 ``board_codes`` 是唯一映射真源（零名称匹配）；缺失快照返回 None，
        由 `compute_position_block` 回退 CSV 成分表（磁盘缓存）。
        """
        if not supply:
            return None
        stocks = supply.get("stocks") or {}
        sectors = supply.get("sectors") or {}
        if not stocks or not sectors:
            return None

        known = {str(code) for code in sectors}
        mapping: dict[str, list[str]] = {}
        for stock_code, row in stocks.items():
            if not isinstance(row, dict):
                continue
            boards = [
                str(board_code)
                for board_code in (row.get("board_codes") or [])
                if str(board_code) in known
            ]
            if boards:
                mapping[str(stock_code)] = sorted(set(boards))
        return mapping or None

    @staticmethod
    def _resolve_leaf_industry_codes(
        universe: dict[str, dict],
        as_of: Any = None,
    ) -> list[str]:
        """真·叶级行业 board_code（108）：TDX 元数据优先，缺失时退回 type 过滤。

        Node 2 的 314 词表里 ``type == "industry_t"`` 可能混入父级层级行，
        `migration_summary` 只能按叶级行业（`split_universe(...)["leaf_industry"]`）聚合。
        本地 TDX 文件不可用/结果为空时 fail-open 回退旧过滤（Node 3 不因元数据缺失中断）。
        ``as_of`` 来自当日供数快照：PIT 优先，缺失回退 replay 元数据。
        """
        universe_codes = {str(code) for code in universe}
        try:
            from src.got.node2.sector_tiers import (
                load_tier_metadata,
                split_universe,
            )

            metadata = load_tier_metadata(as_of=as_of)
            if metadata.members and metadata.leaf_codes:
                split = split_universe(metadata.members, metadata.leaf_codes)
                leaf = sorted(
                    str(code)
                    for code in (split.get("leaf_industry") or {})
                    if str(code) in universe_codes
                )
                if leaf:
                    return leaf
        except Exception as exc:  # noqa: BLE001 — 元数据旁路失败不得击穿 Node 3
            logger.info("[Node 3 v2] 叶级行业元数据不可用，退回 type 过滤: %s", exc)
        return sorted(
            str(code)
            for code, row in universe.items()
            if str((row or {}).get("type") or "") == "industry_t"
        )

    @staticmethod
    def _market_ret(market_context: Optional[MarketContext]) -> Optional[float]:
        """大盘当日收益率（小数）：``today_change`` 各指数均值 / 100。"""
        changes = getattr(market_context, "today_change", None)
        if not isinstance(changes, dict) or not changes:
            return None
        values: list[float] = []
        for raw in changes.values():
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                values.append(value)
        if not values:
            return None
        return sum(values) / len(values) / 100.0

    def _apply_game_engine(
        self,
        result: CapitalContext,
        sector_context: Optional[SectorContext],
        holdings=None,
        *,
        market_context: Optional[MarketContext] = None,
    ) -> CapitalContext:
        """v2.0：按 314 board_code 装配资金状态机（默认开，异常/关闭回退旧口径）。

        `GOT_NODE3_GAME_ENGINE=0` 直接跳过；任何异常只记 warning 并保留旧评分。
        产出：`board_capital_state` / `migration_summary` / `holdings_capital_alerts`
        / `data_quality_metrics`，并把持仓告警挂到
        `evidence.holdings_flow_index['alerts']`。
        """
        sector_flow = result.evidence.sector_flow or {}
        gates = sector_flow.get("gates") or {}
        flow_meta = sector_flow.get("flow_metrics_meta") or {}
        position = result.evidence.position or {}

        metrics: dict[str, Any] = {
            "status": result.status,
            "layer1_coverage": 0.0,
            "layer2_coverage": 0.0,
            "layer3_mapped_count": 0,
            "sse_margin_missing": bool(position.get("sse_margin_missing")),
            "ths_industry_rows": int(gates.get("industry_rows") or 0),
            "ths_concept_rows": int(gates.get("concept_rows") or 0),
            "zscore_blocked": bool(
                gates.get("zscore_blocked") or flow_meta.get("zscore_blocked")
            ),
            "game_engine": "off",
            "universe_size": 0,
            "history_rows_max": 0,
            "history_latest_date": None,
            "history_basis": "none",
            "history_window_gap": None,
        }

        if os.getenv("GOT_NODE3_GAME_ENGINE", "1") == "0":
            metrics["game_engine"] = "disabled"
            result.data_quality_metrics = metrics
            return result

        try:
            from src.got.node3.flow_base import (
                V2_HISTORY_DAYS,
                build_layer1_flow,
                build_migration_summary,
                load_board_state_history,
                resolve_board_universe,
            )
            from src.got.node3.netflow import build_layer3_netflow
            from src.got.node3.position_game import build_layer2_game
            from src.got.node3.state_machine import (
                build_board_states,
                build_holdings_alerts,
                build_semantic_card,
            )

            supply = self._resolve_supply(sector_context)
            universe = resolve_board_universe(sector_context, supply)
            if not universe:
                raise ValueError("板块 universe 为空（无 sector_tiers 且无 supply.sectors）")

            codes = sorted(universe)
            as_of = (supply or {}).get("as_of")
            market_ret = self._market_ret(market_context)
            history = load_board_state_history(codes, days=V2_HISTORY_DAYS)
            layer1 = build_layer1_flow(
                universe, supply, history=history, as_of=as_of
            )
            layer2 = build_layer2_game(universe, position, supply, history=history)
            macro = (supply or {}).get("macro") or {}
            layer3 = build_layer3_netflow(
                universe,
                sector_flow.get("sector_flow_all"),
                sector_flow_metrics=sector_flow.get("sector_flow_metrics"),
                layer1=layer1,
                gates=gates,
                history=history,
                market_amount_total=macro.get("amount_total"),
            )
            states = build_board_states(
                universe,
                layer1,
                layer2,
                layer3,
                market_ret=market_ret,
                history=history,
                as_of=as_of,
            )
            leaf_industry_codes = self._resolve_leaf_industry_codes(
                universe, as_of=(supply or {}).get("as_of")
            )
            migration = build_migration_summary(
                universe, layer1, leaf_industry_codes=leaf_industry_codes or None,
            )
            alerts = build_holdings_alerts(
                holdings, states, universe=universe, supply=supply, position=position,
            )

            board_states: dict[str, BoardCapitalState] = {}
            for code in sorted(states):
                row = states[code] or {}
                card = _sanitize_card(row.get("semantic_card")) or _sanitize_card(
                    build_semantic_card(row)
                )
                board_states[code] = BoardCapitalState(
                    board_code=str(row.get("board_code") or code),
                    board_name=str(
                        row.get("board_name")
                        or (universe.get(code) or {}).get("name")
                        or ""
                    ),
                    capital_phase=str(row.get("capital_phase") or "silent"),
                    phase_dwell_days=int(row.get("phase_dwell_days") or 0),
                    phase_path=list(row.get("phase_path") or []),
                    phase_transition=row.get("phase_transition"),
                    game_realization=row.get("game_realization"),
                    layer1_flow=row.get("layer1_flow") or {},
                    layer2_game=row.get("layer2_game") or {},
                    layer3_netflow=row.get("layer3_netflow") or {},
                    semantic_card=card,
                )

            result.board_capital_state = board_states
            result.migration_summary = migration if isinstance(migration, dict) else None
            result.holdings_capital_alerts = [
                dict(row) for row in (alerts or []) if isinstance(row, dict)
            ]

            # 持仓旁路：把告警挂进现有 holdings_flow_index（无持仓索引则按需新建）
            if result.holdings_capital_alerts or result.evidence.holdings_flow_index is not None:
                index = dict(result.evidence.holdings_flow_index or {})
                index["alerts"] = result.holdings_capital_alerts
                result.evidence.holdings_flow_index = index

            universe_size = len(universe)
            # Layer 1 “可用”只认供数证据（成交份额或成分股成员）；仅 Node 2 今日涨跌幅
            # 不构成资金迁徙读数，无供数快照时不得虚报覆盖。
            layer1_hit = sum(
                1
                for row in layer1.values()
                if row.get("data_available")
                and (
                    row.get("amt_share") is not None
                    or (row.get("member_count") or 0) > 0
                )
            )
            layer2_hit = sum(1 for row in layer2.values() if row.get("data_available"))
            # “mapped” 口径：净额已映射到 board_code 即可（flow_ratio 依赖供数成交额，
            # 无供数时不该把已映射的净流读成缺失）
            layer3_hit = sum(
                1 for row in layer3.values() if not row.get("capital_flow_missing")
            )
            layer1_available = layer1_hit > 0
            layer2_available = layer2_hit > 0
            layer3_available = layer3_hit > 0

            # 三层读数齐备前的态度契约：层 1/2 有、层 3 无 → 显式降级（非 failed）
            if (layer1_available or layer2_available) and not layer3_available:
                result.status = "degraded_no_netflow"
                result.institutional_score = 0.0
                result.institutional_attitude = "neutral"
            elif (
                not layer1_available
                and not layer2_available
                and layer3_available
                and result.status == "normal"
            ):
                # 无新鲜供数快照：Layer 1/2 诚实为空，仅 Layer 3 单层读数不足以报 normal
                result.status = "degraded"
            result.single_dimension = (
                int(layer1_available) + int(layer2_available) + int(layer3_available)
                <= 1
            )

            # 历史基座透明化（D7）：实际行数、最近基期与新鲜度缺口显式留痕。
            history_rows_max = max(
                (int(row.get("history_rows") or 0) for row in layer1.values()),
                default=0,
            )
            latest_dates = sorted(
                str(row.get("history_latest_date"))
                for row in layer1.values()
                if row.get("history_latest_date")
            )
            history_latest_date = latest_dates[-1] if latest_dates else None
            if history_rows_max >= 2:
                history_basis = "history"
            elif history_rows_max == 1:
                history_basis = "single_point"
            else:
                history_basis = "none"
            history_window_gap: Optional[int] = None
            if history_latest_date and as_of:
                try:
                    history_window_gap = (
                        date.fromisoformat(str(as_of)[:10])
                        - date.fromisoformat(history_latest_date[:10])
                    ).days
                except (TypeError, ValueError):
                    history_window_gap = None

            metrics.update({
                "status": result.status,
                "layer1_coverage": (
                    round(layer1_hit / universe_size, 4) if universe_size else 0.0
                ),
                "layer2_coverage": (
                    round(layer2_hit / universe_size, 4) if universe_size else 0.0
                ),
                "layer3_mapped_count": int(layer3_hit),
                "game_engine": "on",
                "universe_size": int(universe_size),
                "history_rows_max": int(history_rows_max),
                "history_latest_date": history_latest_date,
                "history_basis": history_basis,
                "history_window_gap": history_window_gap,
            })
            result.data_quality_metrics = metrics
            return result
        except Exception as exc:  # noqa: BLE001 — v2 失败不得击穿旧链路
            logger.warning("[Node 3 v2] 资金状态机装配失败，回退旧口径: %s", exc)
            metrics["game_engine"] = "fallback_legacy"
            metrics["status"] = result.status
            result.data_quality_metrics = metrics
            return result

    # =================================================================
    # 单维度评分函数
    # =================================================================

    @staticmethod
    def _build_holdings_flow_index(
        sector_flow_evidence: Optional[dict],
        holdings,
    ) -> Optional[dict]:
        """持仓板块资金流索引（H1，2026-10-27）。

        对每个 `holdings.sector_wishes` 板块做「精确 → 别名变体 → 归一化」三级匹配，
        记下命中的真实键与 1d/3d/5d 净流入。用途：
        1. Phase 2 把匹配到的键喂回 `_score_capital`（消除别名口径丢分）；
        2. 未命中的板块显式标 `capital_data_missing`（缺失≠零分，仓库纪律）。

        无持仓诉求 → None（与「有持仓但全未命中」区分开，后者是有效读数）。
        """
        wishes: list[str] = []
        for raw_wish in (getattr(holdings, "sector_wishes", None) or []):
            wish = (raw_wish or "").strip()
            if wish and wish not in wishes:
                wishes.append(wish)
        if not wishes:
            return None

        evidence = sector_flow_evidence or {}
        flow_map: dict[str, float] = evidence.get("sector_flow_all") or {}
        flow_3d: dict[str, float] = evidence.get("sector_flow_all_3d") or {}
        flow_5d: dict[str, float] = evidence.get("sector_flow_all_5d") or {}

        index: dict[str, dict] = {}
        hit_count = 0
        misses: list[str] = []
        bridged: list[str] = []
        from src.got.board_aliases import resolve_holding_flow_bridge

        for wish in wishes:
            matched_key = _resolve_sector_flow_key(wish, flow_map)
            bridge_from = ""
            if not matched_key:
                bridge_key = resolve_holding_flow_bridge(wish)
                if bridge_key:
                    matched_key = _resolve_sector_flow_key(bridge_key, flow_map)
                    if matched_key:
                        bridge_from = wish
                        bridged.append(wish)
            row = {
                "matched": bool(matched_key),
                "matched_key": matched_key or "",
                "bridge_from": bridge_from or None,
                "flow": flow_map.get(matched_key) if matched_key else None,
                "flow_3d": flow_3d.get(matched_key) if matched_key else None,
                "flow_5d": flow_5d.get(matched_key) if matched_key else None,
            }
            index[wish] = row
            if matched_key:
                hit_count += 1
            else:
                misses.append(wish)

        note = ""
        if not flow_map:
            note = "sector_flow_all 不可用（Node 3 降级），全部持仓板块资金维缺失"
        elif misses:
            note = f"{len(misses)} 个持仓板块在 sector_flow_all 三级别名匹配后仍未命中"
        if bridged:
            bridge_note = f"{len(bridged)} 个持仓板块经口径桥接命中: {', '.join(bridged)}"
            note = f"{note}；{bridge_note}" if note else bridge_note

        return {
            "wishes": wishes,
            "index": index,
            "hit_count": hit_count,
            "miss": misses,
            "note": note,
        }

    @staticmethod
    def _score_sector_flow(
        data: Optional[dict],
        sector_context: Optional[SectorContext] = None,
    ) -> Optional[tuple[float, dict]]:
        """板块资金流评分（概念 + 行业）。

        逻辑：
        1. 结构化指标由 `compute_flow_block` 统一产出（净额/gross/flow_ratio/
           参与度/人均/背离/宽度），通道聚合项（融资融券/沪深股通等）剔除
        2. 基础分双写：v2 = 剔通道 Top N 均值 + 资金宽度微调；v1 = 旧口径
           （含通道、无宽度）。`GOT_NODE3_FLOW_SCORE_V1=1` 一键回滚 v1
        3. 主线板块加分（强度×持续性，上限 0.15）
        4. 从归档回读多日序列，计算板块级 3d/5d 日均映射（仍按末 5 日口径）
        5. 水位/状态字段（只增不改分）：每板块 20d Z（样本标准差）、连续正流入天数、
           历史天数；归档不可用时退化为当日单点读数，不抛错
        """
        if data is None:
            return None

        concept_df = data.get("concept")
        industry_df = data.get("industry")
        gates = data.get("gates") or {}
        # 同花顺分页残缺日禁止写 zscore 基准（P0 止损）
        zscore_blocked = bool(gates.get("zscore_blocked"))

        # 数据新鲜度验证（防反爬缓存返回旧数据）
        from datetime import date as _date_cls
        _today_str = _date_cls.today().isoformat()
        for _label, _df in [("concept", concept_df), ("industry", industry_df)]:
            if _df is not None and not _df.empty:
                _fresh = _validate_data_freshness(_df, _today_str)
                if _fresh["stale_data"]:
                    logger.warning(
                        f"[Node 3] {_label} 数据陈旧: {_fresh['detail']}"
                    )

        block = compute_flow_block(concept_df, industry_df)
        if block is None:
            return None

        sector_flow_all: dict[str, float] = block["sector_flow_all"]

        # 基础分版本选择：GOT_NODE3_FLOW_SCORE_V1=1 → 旧口径（含通道、无宽度）一键回滚；
        # 单侧无数据导致所选版本为 None 时自动落到另一版（不静默丢整维）。
        v1_mode = os.getenv("GOT_NODE3_FLOW_SCORE_V1", "0") == "1"
        if not v1_mode and block["score_v2"] is None:
            v1_mode = True
        elif v1_mode and block["score_v1"] is None:
            v1_mode = False
        base_score = block["score_v1"] if v1_mode else block["score_v2"]
        if base_score is None:
            return None
        score_basis = "v1_legacy" if v1_mode else "v2_channels_excluded_breadth"

        # === v2.1 多窗口扩展：从归档回读逐日序列 ===
        # Rollback 开关：DISABLE_NODE3_MULTIDAY=true 回退到单日模式
        _multiday_disabled = os.environ.get("DISABLE_NODE3_MULTIDAY", "").lower() == "true"

        sector_flow_all_3d: dict[str, float] = {}
        sector_flow_all_5d: dict[str, float] = {}
        mainline_consistency_days_map: dict[str, int] = {}
        acceleration: Optional[float] = None

        # 水位/状态字段（v2.2，只增不改）：多读 16 日仅服务新字段，
        # 既有 3d/5d/主线连流仍按末 5 日口径（legacy_sector_series）。
        _HISTORY_MAX_DAYS = 20
        _ZSCORE_MIN_OBS = 5
        archive_sector_series: dict[str, list[tuple[str, float]]] = {}

        if _multiday_disabled:
            logger.info("[Node 3] DISABLE_NODE3_MULTIDAY=true，回退单日模式")
        else:
            # 两次回读：days=5 保持旧 3d/5d/主线连流逐字节口径；days=21 只服务
            # zscore_20d/streak_days 新字段。合并成单次 days=21 会因 loader 的
            # 连续缺失剪枝改变旧口径覆盖，不能用于 v2 生产。
            legacy_sector_series: dict[str, list[tuple[str, float]]] = {}
            try:
                from src.got.persistence import load_capital_flow_series
                legacy_sector_series, _ = load_capital_flow_series(days=5)
            except Exception as e:
                logger.warning(f"[Node 3] 归档 5 日回读失败，多窗口降级: {e}")
                legacy_sector_series = {}
            try:
                from src.got.persistence import load_capital_flow_series
                # 21 日只服务 zscore 历史基准：残缺日（THS 降级/截断）必须剔除，
                # 防止静默残缺污染基准序列（P0 止损）。
                archive_sector_series, _ = load_capital_flow_series(
                    days=21, require_clean=True,
                )
            except Exception as e:
                logger.warning(f"[Node 3] 归档 21 日回读失败，水位字段降级: {e}")
                archive_sector_series = {}

            if legacy_sector_series:
                # 板块级 3d/5d 日均映射（通道聚合项不进下游板块排名）
                for sector_name, series in legacy_sector_series.items():
                    if is_capital_channel(sector_name):
                        continue
                    flows = [flow for _, flow in series]
                    if len(flows) >= 3:
                        sector_flow_all_3d[sector_name] = round(
                            sum(flows[-3:]) / min(len(flows), 3), 2
                        )
                    if len(flows) >= 5:
                        sector_flow_all_5d[sector_name] = round(
                            sum(flows[-5:]) / min(len(flows), 5), 2
                        )

                # 主线板块连续性（连续正流入天数，按板块 dict）
                if sector_context:
                    mainline_names = {
                        f.name for f in (getattr(sector_context, "features", None) or [])
                        if f.lane_hint in ("mainline", "launch")
                    }
                    for ml_name in mainline_names:
                        series = legacy_sector_series.get(ml_name, [])
                        if not series:
                            continue
                        # 从最近一天往前数连续正流入天数
                        consecutive = 0
                        for _, flow in reversed(series):
                            if flow > 0:
                                consecutive += 1
                            else:
                                break
                        mainline_consistency_days_map[ml_name] = consecutive

            # 市场级加速度：口径对齐（仅计算同时有 1d 和 5d 数据的板块）
            common_boards = set(sector_flow_all_5d.keys()) & set(sector_flow_all.keys())
            if common_boards:
                today_common = sum(sector_flow_all[b] for b in common_boards)
                avg_5d_common = sum(sector_flow_all_5d[b] for b in common_boards)
                if today_common > 0 and avg_5d_common > 0:
                    acceleration = round(avg_5d_common / today_common - 1, 3)

        # === 水位/状态字段（v2.2，只增不改分）===
        # 历史窗口：归档序列末 20 日（当前日由 sector_flow_all 补入，总计 ≤21 个观测）。
        history_by_board: dict[str, list[float]] = {}
        for _name, _series in archive_sector_series.items():
            history_by_board[_name] = [
                float(flow) for _, flow in _series[-_HISTORY_MAX_DAYS:]
            ]

        boards_with_history = 0
        zscore_ready = 0
        for board_name, metrics in block["sector_flow_metrics"].items():
            current = sector_flow_all.get(board_name)
            current_f = float(current) if current is not None else None
            history = history_by_board.get(board_name) or []
            if history:
                boards_with_history += 1

            # 连续正流入：从最新（当日）往前数，含当日
            streak_days = 0
            if current_f is not None and current_f > 0:
                streak_days = 1
                for flow in reversed(history):
                    if flow > 0:
                        streak_days += 1
                    else:
                        break

            observations = history + ([current_f] if current_f is not None else [])
            zscore_20d = None
            if current_f is not None and len(observations) >= _ZSCORE_MIN_OBS:
                mean = sum(observations) / len(observations)
                # 样本标准差（ddof=1），与 node6/recall.py 的 z-score 口径一致
                variance = sum(
                    (value - mean) ** 2 for value in observations
                ) / (len(observations) - 1)
                if variance > 0:
                    zscore_20d = round((current_f - mean) / (variance ** 0.5), 4)

            metrics["zscore_20d"] = zscore_20d
            metrics["zscore_20d_n"] = len(observations)
            metrics["streak_days"] = streak_days
            metrics["flow_history_days"] = len(history)
            if zscore_blocked:
                # 残缺日：显式清空 zscore，不给下游一个基于截断样本的水位读数
                metrics["zscore_20d"] = None
                metrics["zscore_blocked"] = True
            if metrics["zscore_20d"] is not None:
                zscore_ready += 1

        flow_metrics_meta = {
            "archived_days": max(
                (len(history) for history in history_by_board.values()), default=0
            ),
            "boards_with_history": boards_with_history,
            "zscore_ready": zscore_ready,
            "source": "capital_flow_series",
        }
        if zscore_blocked:
            flow_metrics_meta["zscore_blocked"] = True
            flow_metrics_meta["zscore_ready"] = 0

        # === 主线板块加分：强度×持续性（上限 0.15）===
        mainline_bonus = 0.0
        if sector_context and sector_flow_all:
            # 强度：主线板块在当日的百分位排名（0~1）
            sorted_flows = sorted(sector_flow_all.values())
            n_sectors = len(sorted_flows)
            mainline_names = {
                f.name for f in (getattr(sector_context, "features", None) or [])
                if f.lane_hint in ("mainline", "launch")
            }
            mainline_pct_ranks = []
            for ml_name in mainline_names:
                flow = sector_flow_all.get(ml_name)
                if flow is not None and n_sectors > 0:
                    # 计算百分位排名
                    rank = sum(1 for f in sorted_flows if f <= flow) / n_sectors
                    mainline_pct_ranks.append(rank)

            if mainline_pct_ranks and mainline_consistency_days_map:
                avg_pct = sum(mainline_pct_ranks) / len(mainline_pct_ranks)
                max_consistency = max(mainline_consistency_days_map.values())
                # 强度 × 持续性，上限 0.15
                mainline_bonus = clip(avg_pct * max_consistency * 0.02, 0, 0.15)

        final_score = clip(base_score + mainline_bonus, -1.0, 1.0)

        return final_score, {
            "score": round(final_score, 4),
            "score_basis": score_basis,
            "score_v1": block["score_v1"],
            "score_v2": block["score_v2"],
            "top_concepts": block["top_concepts"],
            "top_industries": block["top_industries"],
            "sector_flow_all": sector_flow_all,
            "sector_flow_metrics": block["sector_flow_metrics"],
            "market_flow": block["market_flow"],
            "channels_excluded": block["channels_excluded"],
            "sector_flow_all_3d": sector_flow_all_3d,
            "sector_flow_all_5d": sector_flow_all_5d,
            "mainline_consistency_days": mainline_consistency_days_map,
            "flow_metrics_meta": flow_metrics_meta,
            "acceleration": acceleration,
            "mainline_bonus": mainline_bonus > 0,
            "timestamp": data.get("timestamp"),
            "gates": gates,
        }

    # =================================================================
    # 规则 Reasoning（零 LLM）
    # =================================================================

    @staticmethod
    def _fallback_reasoning(ctx: CapitalContext) -> str:
        """降级 reasoning（LLM 不可用时使用）。"""
        parts = [f"机构态度评分 {ctx.institutional_score:.3f}（{ctx.institutional_attitude}）。"]

        if ctx.evidence.sector_flow:
            sf = ctx.evidence.sector_flow
            concepts = "、".join(sf.get("top_concepts", [])[:3]) or "无"
            parts.append(f"板块资金流净流入：{concepts}。")
            market_flow = sf.get("market_flow") or {}
            breadth = market_flow.get("breadth")
            if isinstance(breadth, (int, float)):
                parts.append(f"市场资金宽度 {breadth:.0%}。")
            metrics = sf.get("sector_flow_metrics") or {}
            # 两向分开报：正向背离只在净流入板上才是「吸筹未涨」，
            # 净流出板的 +div 只是「跌得多但流出较少」，属相对位置差而非流入信号。
            absorb = sorted(
                (
                    (name, row["divergence"])
                    for name, row in metrics.items()
                    if isinstance(row, dict)
                    and row.get("divergence") is not None
                    and row["divergence"] > 0
                    and (row.get("net") or 0) > 0
                ),
                key=lambda kv: -kv[1],
            )[:2]
            exodus = sorted(
                (
                    (name, row["divergence"])
                    for name, row in metrics.items()
                    if isinstance(row, dict)
                    and row.get("divergence") is not None
                    and row["divergence"] < 0
                ),
                key=lambda kv: kv[1],
            )[:2]
            if absorb:
                parts.append(
                    "资金强于价格(吸筹未涨): "
                    + "、".join(f"{name}({value:+.2f})" for name, value in absorb) + "。"
                )
            if exodus:
                parts.append(
                    "价格强于资金(价涨资金撤): "
                    + "、".join(f"{name}({value:+.2f})" for name, value in exodus) + "。"
                )
            # 资金类型总量（与板块方位正交）：杠杆盘 / 北向通道当日净进出
            channels = market_flow.get("channels") or {}
            margin_net = (channels.get("融资融券") or {}).get("net")
            north_net = sum(
                (channels.get(key) or {}).get("net") or 0.0
                for key in ("沪股通", "深股通", "陆股通")
            )
            type_parts = []
            if isinstance(margin_net, (int, float)):
                type_parts.append(f"两融标的成交净额 {margin_net:+.0f}亿")
            if north_net:
                type_parts.append(f"北向通道 {north_net:+.0f}亿")
            if type_parts:
                parts.append("通道净额(全市场聚合): " + "、".join(type_parts) + "。")
        # 位置轴（谁的钱）：位置层(date 收盘) 与 流量层(date 当日) 分行，禁止混算
        position = ctx.evidence.position or {}
        summary = position.get("summary") or {}
        alignment = position.get("alignment") or {}
        position_date = alignment.get("position_date") or "T-1"
        board_iso = alignment.get("board_flow_date") or "当日"
        flow_layer = alignment.get("flow_layer_date")
        flow_iso = flow_layer or board_iso
        lag = alignment.get("lag_trading_days")
        flow_lag = alignment.get("flow_lag_trading_days")
        leverage_total = summary.get("leverage_balance_total")
        if isinstance(leverage_total, (int, float)):
            top_rows = ((position.get("positions") or {}).get("leverage") or {}).get("top") or []
            tops = "、".join(f"{r.get('name', '')}({r.get('balance', 0):.0f}亿)" for r in top_rows[:3])
            parts.append(
                f"杠杆位置({position_date} 收盘): 融资余额合计 {leverage_total:.0f}亿"
                + (f"，集中 {tops}" if tops else "") + "。"
            )
        if isinstance(summary.get("leverage_net"), (int, float)):
            parts.append(f"杠杆增量({position_date} 当日): {summary['leverage_net']:+.2f}亿。")
        flow_parts = []
        if isinstance(summary.get("institution_net"), (int, float)):
            flow_parts.append(f"机构 {summary['institution_net']:+.2f}亿")
        if isinstance(summary.get("hot_money_net"), (int, float)):
            flow_parts.append(f"游资 {summary['hot_money_net']:+.2f}亿")
        if isinstance(summary.get("block_trade_amount"), (int, float)) and summary["block_trade_amount"]:
            flow_parts.append(f"大宗成交 {summary['block_trade_amount']:.2f}亿")
        if flow_parts:
            parts.append(f"资金类型({flow_iso}): " + "、".join(flow_parts) + "。")
        if isinstance(lag, int) and lag > 0:
            parts.append(f"杠杆层(两融 T+1)比板块流向({board_iso})滞后 {lag} 个交易日，两数不可相减。")
        if isinstance(flow_lag, int) and flow_lag > 0:
            parts.append(
                f"机构/游资/大宗为 {flow_layer}（滞后 {flow_lag} 个交易日），"
                f"与板块净额({board_iso})不同日，不可同日对读。"
            )
        # ── v2.0 观测引擎读数（只增不改：旧行逐字节保留）──
        migration = ctx.migration_summary or {}
        if migration:
            inflows = _row_names(
                migration.get("top_inflow_industries")
                or migration.get("inflow_industries")
                or migration.get("top_inflow")
            )[:5]
            outflows = _row_names(
                migration.get("top_outflow_industries")
                or migration.get("outflow_industries")
                or migration.get("top_outflow")
            )[:5]
            if inflows:
                parts.append("资金迁徙蓄水行业: " + "、".join(inflows) + "。")
            if outflows:
                parts.append("资金迁徙失血行业: " + "、".join(outflows) + "。")
        if ctx.board_capital_state:
            phase_counts: dict[str, int] = {}
            for state in ctx.board_capital_state.values():
                phase = getattr(state, "capital_phase", None) or "silent"
                phase_counts[phase] = phase_counts.get(phase, 0) + 1
            order = (
                ("confirming", "确认"),
                ("probing", "试探"),
                ("climax", "高潮"),
                ("fading", "退潮"),
                ("silent", "静默"),
            )
            segments = [
                f"{label} {phase_counts[key]}"
                for key, label in order
                if phase_counts.get(key)
            ]
            if segments:
                parts.append(
                    "板块资金阶段: " + " / ".join(segments)
                    + f"（共 {len(ctx.board_capital_state)} 板）。"
                )
        if ctx.holdings_capital_alerts:
            parts.append(f"持仓资金告警 {len(ctx.holdings_capital_alerts)} 条。")

        if ctx.missing_dimensions:
            parts.append(f"缺失维度: {'、'.join(ctx.missing_dimensions)}。")

        return "".join(parts)

    # =================================================================
    # Mock 输出
    # =================================================================

    def _mock_output(self) -> CapitalContext:
        """Mock 输出"""
        return CapitalContext(
            status="normal",  # 北向死链摘除后，仅 sector_flow 单维即为正常
            institutional_attitude="neutral",
            institutional_score=0.05,
            single_dimension=True,  # 缺陷③A：仅剩 sector_flow 单维口径
            evidence=CapitalEvidence(
                sector_flow={
                    "score": 0.15,
                    "top_concepts": ["AI视频(42亿)", "碳基指数(63亿)"],
                    "top_industries": ["种植业(1.8亿)"],
                    "mainline_bonus": False,
                    "timestamp": "mock",
                },
            ),
            missing_dimensions=[],
            reasoning="[Mock] 板块资金小幅流入（单维口径）。整体中性。",
            data_quality=DataQuality(
                available_fields=["sector_flow"],
            ),
        )


# =============================================================================
# 工具函数
# =============================================================================

def _sanitize_card(text: Any) -> str:
    """semantic_card 兜底清洗：去 None/nan 文本，压空白，≤80 字。"""
    if text is None:
        return ""
    card = str(text).strip()
    if not card:
        return ""
    for bad in ("NoneType", "None", "NaN", "nan"):
        card = card.replace(bad, "")
    return " ".join(card.split())[:80].strip()


def _row_names(rows: Any) -> list[str]:
    """迁徙摘要行 → 名称列表（兼容 str / dict / (name, value) 三种形态）。"""
    if isinstance(rows, dict):
        rows = [rows]
    names: list[str] = []
    for row in rows or []:
        if isinstance(row, str):
            name = row.strip()
        elif isinstance(row, dict):
            name = str(
                row.get("name")
                or row.get("board_name")
                or row.get("industry")
                or row.get("code")
                or ""
            ).strip()
        elif isinstance(row, (list, tuple)) and row:
            name = str(row[0]).strip()
        else:
            name = ""
        if name:
            names.append(name)
    return names


def _resolve_sector_flow_key(name: str, flow_map: dict[str, float]) -> Optional[str]:
    """板块名 → sector_flow_all 真实键：精确 → 别名变体 → 归一化（与 screener 同口径）。

    screener `_score_capital` 用同样三级顺序匹配；本函数只返回「命中的键」，
    供 Node 3 留痕 / Phase 2 回喂，避免两处各写一套顺序。
    """
    if not name or not flow_map:
        return None
    from src.got.board_aliases import normalize_sector_name, sector_name_variants

    if name in flow_map:
        return name
    for variant in sector_name_variants(name):
        if variant in flow_map:
            return variant
    canon = normalize_sector_name(name)
    for key in flow_map:
        if normalize_sector_name(key) == canon:
            return key
    return None
