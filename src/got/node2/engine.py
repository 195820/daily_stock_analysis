"""Node 2 引擎：SectorAnalysisNode 编排（取数 → 特征 → 路由 → 输出）。"""

from __future__ import annotations

import asyncio
import os
from data_provider.base import DataFetcherManager
from datetime import date
from src.got import family_embed
from src.got.indicators import clip
from src.got.schemas import (
    DataQuality,
    LaunchSignal,
    LifecycleInfo,
    MarketContext,
    Node2Diagnostics,
    SectorContext,
    SectorDetail,
)
from src.got.sector_lifecycle import (
    EXPANSION_END,
    LAUNCH_END,
    MATURE_FLOOR,
    LifecycleState,
    build_lifecycle_evidence,
    lifecycle_state_from_prev_trend,
    lifecycle_weight,
    map_lifecycle_phase,
    phase_age_inputs,
)
from typing import Optional
import logging
from src.got.node2.constants import Node2Constants
from src.got.node2.data import DataMixin
from src.got.node2.output import NODE2_UNIVERSE_MIN_BARS
from src.got.node2.routing import derive_labels
from src.got.node2.features import FeaturesMixin
from src.got.node2.lifecycle import LifecycleMixin
from src.got.node2.scoring import ScoringMixin
from src.got.node2.theme import ThemeMixin
from src.got.node2.industry import IndustryMixin
from src.got.node2.persistence import PersistenceMixin
from src.got.node2.output import OutputMixin
from src.got.node2.diagnostics import DiagnosticsMixin
from src.got.node2.sector_tiers import (
    SCHEME_IND1_CONA2,
    SUPPORTED_SCHEMES,
    build_sector_tier_report,
    load_tier_metadata,
)

logger = logging.getLogger(__name__)


class SectorAnalysisNode(Node2Constants, DataMixin, FeaturesMixin, LifecycleMixin, ScoringMixin, ThemeMixin, IndustryMixin, PersistenceMixin, OutputMixin, DiagnosticsMixin):
    """Node 2 引擎：SectorAnalysisNode 编排（取数 → 特征 → 路由 → 输出）。"""

    def __init__(self, use_mock: bool = True, got_runtime=None):
        self.use_mock = use_mock
        self.got_runtime = got_runtime
        self._fetcher_manager: Optional[DataFetcherManager] = None
        # 连续相位：启动供给通道质量 + 交易日历缓存（每次 run 重置）
        self._phase_data_quality: dict = self._empty_phase_data_quality("enabled")
        self._lifecycle_calendar: Optional[list[date]] = None
        # 全量原始相位（含 neutral/dormant），供 `_save_sector_trends` 继承 anchor
        self._raw_lifecycle_by_code: dict[str, LifecycleState] = {}

    @property
    def fetcher(self) -> DataFetcherManager:
        """懒加载 DataFetcherManager（替代直连 _EastMoneyClient）。"""
        if self._fetcher_manager is None:
            self._fetcher_manager = DataFetcherManager()
        return self._fetcher_manager

    async def run(
        self,
        market_context: MarketContext,
        holdings=None,
        as_of: Optional[date] = None,
        bar_complete: bool = True,
    ) -> SectorContext:
        """执行板块分析。

        流程：获取数据 → 5维强度 → 启动信号 → 过热信号 → 状态判定 → 分级 → 生命周期 → LLM reasoning

        holdings: H1 持仓上下文（`src.got.holdings_context.HoldingsContext`，None=无持仓诉求）。
        仅用于「持仓板块兜底追踪」：诉求板块若未被当日候选集覆盖，补拉 K 线单独评分，
        结果落 `holdings_sectors`/`holdings_coverage`，**不参与**主线/埋伏分类与截面排名分母。
        as_of: 业务日（缺省 = date.today()）；补齐历史日时所有持久化/供数/日历均跟随业务日。
        bar_complete: 当日 bar 是否完整；透传生命周期证据，盘中 False 只推进日历年龄。
        """
        if self.use_mock:
            logger.info("[Node 2] 使用 mock 数据")
            return self._mock_output()

        business_date = as_of or date.today()
        logger.info("[Node 2] 开始真实板块分析...")

        quality = DataQuality()

        try:
            # Step 0: 获取同花顺板块热度（辅助维度）
            ths_hot_sectors = await self._fetch_ths_hot_sectors()

            # Step 1: 并发获取板块数据
            sectors_raw = await self._fetch_sector_data(quality)
            if not sectors_raw:
                logger.warning("[Node 2] 板块数据不可用，返回降级空结果")
                quality.fetch_failed_fields.append("all_sector_data")
                quality.missing_fields.append("concept_board_list")
                return SectorContext(
                    status="degraded",
                    data_quality=quality,
                    diagnostics=Node2Diagnostics(
                        degradation_notes=["板块数据源不可用（mootdx TCP 连接失败）"],
                    ),
                    reasoning="板块数据源不可用（mootdx TCP 连接失败），跳过板块分析",
                )

            # Step 1.5: 加载板块趋势历史（跨日连续性）
            prev_trends = self._load_all_sector_trends(sectors_raw, as_of=business_date)

            # Step 1.51: 连续相位运行期缓存（enabled）
            # 交易日历一次性构造（覆盖最早锚日..今日），不逐板块扫描日历
            self._raw_lifecycle_by_code = {}
            self._lifecycle_calendar = None
            anchors: list[Optional[date]] = []
            for trend in prev_trends.values():
                anchors.append(trend.get("lifecycle_anchor_date"))
                anchors.append(trend.get("wave_start_date"))
            self._ensure_lifecycle_calendar(anchors, business_date)

            # Step 1.52: 成分股涨跌幅批量预取（v2 过热 D7/D9 数据源，计划 §4.1）
            # 只对前日 actionable + 今日大涨板块预取，失败降级为代理口径
            await asyncio.to_thread(
                self._prefetch_constituent_stats, sectors_raw, prev_trends,
            )

            # Step 1.53: vol20 截面分位（P1 启动条件的波动率维度）
            # 分位在「当日 matched 候选集」上计算，与研究口径（358 板块全缓存）分母不同；
            # 缺 K 线的板块不参与分位、vol20_pct=None → 不启动（不是静默通过）。
            vol_pairs: list[tuple[str, float]] = []
            for sector_info in sectors_raw:
                code = sector_info.get("code")
                if not code:
                    continue
                v = self._compute_vol20(self._klines_to_df(sector_info.get("klines") or []))
                if v is not None:
                    vol_pairs.append((code, v))
            vol_pairs.sort(key=lambda x: x[1])
            n_vol = len(vol_pairs)
            vol20_pct_by_code = {
                c: (k + 0.5) / n_vol for k, (c, _) in enumerate(vol_pairs)
            }

            # Step 1.55: 提前计算市场方向（用于 regime-dependent P0 门槛）
            # 基于板块 K 线 T-0 涨跌幅判断：普涨/普跌/分化
            early_direction = self._early_market_direction(sectors_raw)
            logger.info(f"[Node 2] 提前市场方向: {early_direction}")

            # Step 1.6: 两阶段评分（Node 2 v2）
            # Pass 1: 计算所有板块原始指标
            all_raw_metrics: list[dict[str, float]] = []
            valid_indices: list[int] = []
            for i, sector_info in enumerate(sectors_raw):
                klines = sector_info.get("klines", [])
                df = self._klines_to_df(klines)
                if df is None or len(df) < 15:
                    all_raw_metrics.append({
                        "price_momentum": 0.0,
                        "turnover_expansion": 1.0,
                        "relative_strength": 0.0,
                        "breadth_health": 0.5,
                    })
                    continue
                raw = self._calculate_raw_metrics(df, sector_info)
                all_raw_metrics.append(raw)
                valid_indices.append(i)

            # Pass 2: 截面百分位排名
            all_ranked = self._apply_cross_sectional_ranking(all_raw_metrics)

            # Pass 2.5: 预计算全部 strength_score（供 RRG RS-Ratio 截面排名）
            all_scores_today: list[float] = []
            for ranked in all_ranked:
                score = self._calc_strength_score(ranked)
                all_scores_today.append(score)

            # 记录有效维度到 DataQuality
            has_breadth = any(
                s.get("up_count", 0) + s.get("down_count", 0) > 0
                for s in sectors_raw
            )
            quality.effective_dimensions = {
                "price_momentum": True,
                "turnover_expansion": True,
                "relative_strength": True,
                "breadth_health": has_breadth,
            }
            quality.board_fetch_stats = {
                "total": len(sectors_raw),
                "success": len(valid_indices),
                "failed": len(sectors_raw) - len(valid_indices),
            }

            # Step 2: 逐板块分析（使用百分位排名后的指标）
            analyzed = []
            bars_by_code: dict[str, int] = {}
            for i, sector_info in enumerate(sectors_raw):
                prev_trend = prev_trends.get(sector_info["code"])
                ranked_indicators = all_ranked[i] if i < len(all_ranked) else None
                detail = self._analyze_single_sector(
                    sector_info, market_context, quality,
                    prev_trend=prev_trend,
                    ranked_indicators=ranked_indicators,
                    ths_hot_sectors=ths_hot_sectors,
                    market_direction=early_direction,
                    all_scores_today=all_scores_today,
                    vol20_pct=vol20_pct_by_code.get(sector_info["code"]),
                    as_of=business_date,
                    bar_complete=bar_complete,
                )
                if detail is not None:
                    analyzed.append(detail)
                    bars_by_code[detail.code] = self._count_valid_closes(
                        sector_info.get("klines") or [],
                    )

            if not analyzed:
                logger.warning("[Node 2] 所有板块分析失败，返回降级空结果")
                quality.fetch_failed_fields.append("all_sector_analysis")
                return SectorContext(
                    status="degraded",
                    data_quality=quality,
                    diagnostics=Node2Diagnostics(
                        degradation_notes=["板块数据分析全部失败"],
                    ),
                    reasoning="板块数据分析全部失败，跳过板块分析",
                )

            # Step 3: 特征装配（node2.v2：无硬桶、无 Node 2 截断）
            # 分组 / 候选短名单 / A6 词表全部由 Node 6 自行融合（同 release 迁移）。
            result = SectorContext(
                features=list(analyzed),
                market_direction=self._classify_market_direction(analyzed),
            )

            # Step 3.0: v5-defensive 供数 + Node 2 定稿 Ind-1+Con-A2 分级
            # 供数快照是纯只读输入；缺失时 no-op，保持旧 v2 行为。
            # 分级只改 `supply_tier` 与 `candidate_universe`，不改评分/生命周期。
            _supply = None
            _tier_report = None
            try:
                from src.got.node2.defensive_supply import load_supply_snapshot

                _supply_date = (
                    os.getenv("GOT_DEFENSIVE_SUPPLY_DATE")
                    or os.getenv("GOT_NODE2_TIER_DATE")
                    or business_date
                )
                _supply = load_supply_snapshot(_supply_date)
                if _supply is not None:
                    result.defensive_supply = _supply.to_dict()
                    _meta = getattr(_supply, "meta", {}) or {}
                    _n_stocks = _meta.get("n_stocks", _meta.get("stocks", 0))
                    _n_sectors = _meta.get("n_sectors", _meta.get("sectors", 0))
                    result.notes.append(
                        "ℹ️ [v5-defensive] 供数快照已挂载: "
                        f"stocks={_n_stocks} sectors={_n_sectors} "
                        f"as_of={getattr(_supply, 'as_of', '')}"
                    )
                    logger.info(
                        "[Node 2] v5-defensive 供数快照已挂载: stocks=%s sectors=%s",
                        _n_stocks,
                        _n_sectors,
                    )
                    _tier_report = self._apply_sector_tier_scheme(analyzed, _supply)
                    if _tier_report is not None:
                        result.sector_tiers = dict(_tier_report.tiers)
                        result.sector_tier_counts = {
                            **_tier_report.counts,
                            "industry_active_core": _tier_report.industry_counts["active_core"],
                            "industry_dormant": _tier_report.industry_counts["dormant"],
                            "industry_veto_shell": _tier_report.industry_counts["veto_shell"],
                            "concept_active_core": _tier_report.concept_counts["active_core"],
                            "concept_dormant": _tier_report.concept_counts["dormant"],
                            "concept_veto_shell": _tier_report.concept_counts["veto_shell"],
                        }
                        result.supply_tier_scheme = _tier_report.scheme
                        result.notes.append(
                            "ℹ️ [Node 2 定稿] Ind-1+Con-A2: "
                            f"active={_tier_report.counts['active_core']} "
                            f"(行业 {_tier_report.industry_counts['active_core']} + "
                            f"概念 {_tier_report.concept_counts['active_core']}) "
                            f"dormant={_tier_report.counts['dormant']} "
                            f"veto={_tier_report.counts['veto_shell']}"
                        )
            except Exception as _supply_exc:  # noqa: BLE001 — 供数旁路失败不得击穿 Node 2
                logger.warning("[Node 2] v5-defensive 供数/分级失败（已忽略）: %s", _supply_exc)

            # Step 3.4: 主线家族聚合（数据驱动相关性聚类，替代硬编码关键词）
            result.theme_families = self._build_theme_families(analyzed, sectors_raw)

            # Step 3.4c: 「其他」板块的 embedding 家族兜底（WI-P1-7(b)，2026-10-06）
            # 三态开关 GOT_FAMILY_EMBED_FALLBACK：off（缺省）/ shadow / enabled。
            # 复用 glue_pipeline 的 L1 向量检索件，但走生产独立开关（计划 §315 红线：
            # glue_pipeline 本身仍 replay-only，本处只借 embed_texts/retrieve_topk/缓存惯例）。
            # off 时 resolve_family_overrides 立即返回、不触网不改判 → 旧路径逐字节不变。
            # 阈值同为环境变量读取期取值（缺省值为未标定启发式，先由 shadow 攒读数）。
            fe_min_score = float(os.getenv("GOT_FAMILY_EMBED_MIN_SCORE", "0.55"))
            fe_min_margin = float(os.getenv("GOT_FAMILY_EMBED_MIN_MARGIN", "0.05"))
            fe_report: Optional[dict] = None
            try:
                fe_report = await family_embed.resolve_family_overrides(
                    [{"code": s.code, "name": s.name} for s in analyzed],
                    business_date,
                    min_score=fe_min_score,
                    min_margin=fe_min_margin,
                )
            except Exception as e:  # noqa: BLE001 — 兜底能力异常不得影响 Node 2 主流程
                logger.warning("[Node 2] 家族 embedding 兜底异常，保持原家族判定: %s", e)
                fe_report = None
            if fe_report and fe_report.get("mode", "off") != "off":
                result.family_embed_shadow = fe_report
                if fe_report["mode"] == "enabled" and fe_report["overrides"]:
                    # 只改 frame_group，不改 state/score；后续家族拥挤/主线聚合/Node 6
                    # 家族中继（frame_group_lookup）自然消费新家族
                    for s in analyzed:
                        hit = fe_report["overrides"].get(s.name)
                        if hit:
                            s.frame_group = hit["family"]
                    result.notes.append(
                        f"ℹ️ [家族兜底 enabled] embedding 兜底改判 {len(fe_report['overrides'])} "
                        f"个原「其他」板块（阈值 score≥{fe_min_score}/margin≥{fe_min_margin}）"
                    )
                    logger.info("[Node 2] 家族兜底 enabled: %s", list(fe_report["overrides"]))

            # Step 3.4a: 跨板块拥挤检测（R2）—— 必须在兜底改判之后，拥挤才能看到新家族
            crowding_warnings = self._detect_family_crowding(analyzed)
            if crowding_warnings:
                result.notes.extend(crowding_warnings)
                logger.info(f"[Node 2] 家族拥挤警示: {crowding_warnings}")

            # Step 3.3b: 高召回候选宇宙 + 相位留痕（只描述，不截断）
            result.phase_lookup = {
                s.name: s.lifecycle.model_dump(mode="json")
                for s in analyzed
                if s.name and s.lifecycle is not None
            }
            result.candidate_universe = self._build_candidate_universe(
                analyzed, bars_by_code, bar_complete=bar_complete,
            )
            if _tier_report is not None:
                _allowed = _tier_report.active_codes
                _before = list(result.candidate_universe)
                _filtered = [code for code in _before if code in _allowed]
                if _before and not _filtered:
                    # 供数日期/代码口径不一致时不得把候选池清空；保留旧 v2 并留痕。
                    result.notes.append(
                        "⚠️ [Node 2 定稿] active_core 与当日候选零交集，"
                        "保留旧 v2 候选池并跳过本次分级过滤"
                    )
                else:
                    result.candidate_universe = _filtered
                    _dropped = len(_before) - len(_filtered)
                    if _dropped:
                        result.notes.append(
                            f"ℹ️ [Node 2 定稿] 候选宇宙按 active_core 过滤: "
                            f"{len(_before)} → {len(_filtered)}（剔除 {_dropped}）"
                        )

            # Step 3.4b: 行业板块双视角（Node 2 v2，与概念板块独立评分）
            result.industry_top = await self._fetch_and_score_industry_boards(quality)

            # Step 3.4c（H1 持仓供数，2026-10-27）：持仓板块兜底追踪
            # 原则②「前序节点给持仓供数」：持仓诉求板块若跌出当日候选集，其 lifecycle 会缺失，
            # Phase 2 落 40/60 降温档（用户投诉「埋伏持仓被误判减仓」的结构根因）。
            # 补拉只对该诉求子集（≤持仓数），排名用「原候选集 + 补拉集」的合并截面——
            # 原 analyzed 的 ranked_indicators 仍取原排名结果，故现有板块评分逐字节不变。
            # 供数旁挂：任何异常都不得击穿 Node 2 主链（与影子产物同一纪律）。
            try:
                holdings_details, holdings_coverage = await self._track_holdings_sectors(
                    holdings=holdings,
                    sectors_raw=sectors_raw,
                    all_raw_metrics=all_raw_metrics,
                    all_scores_today=all_scores_today,
                    prev_trends=prev_trends,
                    market_context=market_context,
                    quality=quality,
                    ths_hot_sectors=ths_hot_sectors,
                    market_direction=early_direction,
                )
                result.holdings_sectors = holdings_details
                result.holdings_coverage = holdings_coverage
            except Exception as _h_exc:  # noqa: BLE001
                logger.warning("[Node 2] 持仓板块兜底追踪失败（已忽略）: %s", _h_exc)
                result.holdings_sectors = []
                result.holdings_coverage = None

            # Step 3.5: 降级摘要 + 可信度标记（Node 2 v2）
            quality.degradation_summary = self._build_degradation_summary(quality)
            failed_count = quality.board_fetch_stats.get("failed", 0) if quality.board_fetch_stats else 0
            total_count = quality.board_fetch_stats.get("total", 1) if quality.board_fetch_stats else 1
            if failed_count / max(total_count, 1) > 0.3:
                result.confidence_level = "low"
            elif failed_count > 0:
                result.confidence_level = "medium"
            else:
                result.confidence_level = "high"

            result.data_quality = quality

            # Step 3.5b: 全量板块→强度映射（P0-1: 供 Node 6 蓄水池升格消费）
            result.strength_lookup = {
                s.name: s.strength_score for s in analyzed if s.name
            }
            # Q2 audit: THS 板块热度归档（供 Node 6 G2/G3 闸门消费）
            result.ths_hot_sectors = ths_hot_sectors


            # Step 3.5c: 诊断块（观察清单 + 通道质量 + 降级留痕；只观察）
            universe_set = set(result.candidate_universe)
            universe_notes = []
            for d in analyzed:
                if d.code in universe_set:
                    continue
                if d.supply_tier in ("dormant", "veto_shell"):
                    reason = f"Ind-1+Con-A2={d.supply_tier}"
                elif d.supply_tier == "unclassified":
                    reason = "Ind-1+Con-A2=unclassified"
                elif bars_by_code.get(d.code, 0) < NODE2_UNIVERSE_MIN_BARS:
                    reason = "K线不足 %d 根" % NODE2_UNIVERSE_MIN_BARS
                else:
                    reason = "生命周期数据状态非 ok"
                universe_notes.append(f"候选宇宙剔除: {d.code}({d.name}) — {reason}")
            result.diagnostics = self._build_diagnostics(
                analyzed, self._phase_data_quality, quality, extra_notes=universe_notes,
            )

            # Step 3.6: 板块趋势持久化（跨日记忆）
            self._save_sector_trends(
                analyzed,
                lifecycle_override=self._raw_lifecycle_by_code,
                as_of=business_date,
                bar_complete=bar_complete,
            )

            # Step 4: LLM 生成 reasoning
            result.reasoning = self._fallback_reasoning(result)

            lane_counts: dict[str, int] = {}
            for detail in result.features:
                lane_counts[detail.lane_hint or "neutral"] = (
                    lane_counts.get(detail.lane_hint or "neutral", 0) + 1
                )
            logger.info(
                f"[Node 2] 完成 — 特征 {len(result.features)} 个，"
                f"候选宇宙 {len(result.candidate_universe)} 个，车道: {lane_counts}"
            )
            return result

        except Exception as e:
            logger.error(f"[Node 2] 板块分析失败: {e}", exc_info=True)
            raise

    def _apply_sector_tier_scheme(self, analyzed, supply):
        """把 Ind-1+Con-A2 分级写到特征行；返回报告或 None（回退旧 v2）。"""
        raw_scheme = os.getenv("GOT_NODE2_TIER_SCHEME", SCHEME_IND1_CONA2)
        scheme = (raw_scheme or "").strip().lower() or SCHEME_IND1_CONA2
        if scheme in {"v2", "off", "0", "false", "no"}:
            return None
        if scheme not in SUPPORTED_SCHEMES:
            logger.warning("[Node 2] 未知 tier scheme=%s，回退旧 v2", scheme)
            return None
        members_path = os.getenv("GOT_NODE2_BOARD_MEMBERS") or None
        tdxhy_path = os.getenv("GOT_NODE2_TDXHY") or None
        metadata = load_tier_metadata(
            as_of=getattr(supply, "as_of", None),
            members_path=members_path,
            tdxhy_path=tdxhy_path,
        )
        members = metadata.members
        leaf_codes = metadata.leaf_codes
        if not members or not leaf_codes:
            logger.warning(
                "[Node 2] tier 元数据缺失（members=%s leaf=%s source=%s），回退旧 v2",
                bool(members),
                bool(leaf_codes),
                metadata.source,
            )
            return None
        report = build_sector_tier_report(
            supply.sectors,
            supply.stocks,
            members,
            leaf_codes,
            scheme=scheme,
            metadata_source=metadata.source,
            as_of=metadata.as_of,
        )
        for detail in analyzed:
            detail.supply_tier = report.tiers.get(detail.code, "unclassified")
        logger.info(
            "[Node 2] tier scheme=%s active=%s dormant=%s veto=%s source=%s as_of=%s",
            report.scheme,
            report.counts["active_core"],
            report.counts["dormant"],
            report.counts["veto_shell"],
            report.metadata_source,
            report.as_of,
        )
        return report

    def _analyze_single_sector(
        self,
        sector_info: dict,
        market_context: MarketContext,
        quality: DataQuality,
        prev_trend: Optional[dict] = None,
        ranked_indicators: Optional[dict[str, float]] = None,
        ths_hot_sectors: Optional[dict[str, float]] = None,
        market_direction: str = "分化",
        all_scores_today: Optional[list[float]] = None,
        vol20_pct: Optional[float] = None,
        as_of: Optional[date] = None,
        bar_complete: bool = True,
    ) -> Optional[SectorDetail]:
        """对单个板块执行特征计算：强度 → RRG → 相位 → 风险/车道标签。

        v2 只产**特征行**：不写桶、不决定候选。相位机（`_apply_lifecycle_state_machine`）
        的结果只作为中间量，经 `derive_labels` 转成 `risk` / `lane_hint` / `tier_hint`。

        Args:
            prev_trend: 前日 SQLite 趋势记录（用于相位/EMA 连续性）
            ranked_indicators: 预计算的截面百分位排名指标
            ths_hot_sectors: 同花顺板块热度字典 {板块名: 热度值}（辅助加成）
            all_scores_today: 当日全部板块 strength_score（供 RRG RS-Ratio 截面排名）
            vol20_pct: 当日 matched 候选集内的 vol20 截面分位（P1 启动条件；None=不启动）
            as_of: 业务日（缺省 = date.today()）；生命周期证据 trade_date
            bar_complete: 当日 bar 是否完整；透传生命周期证据
        """
        klines = sector_info.get("klines", [])
        df = self._klines_to_df(klines)
        if df is None or len(df) < 15:
            return None

        # 1) 强度评分（优先用预计算的百分位排名，否则回退到单板块独立评分）
        if ranked_indicators is not None:
            indicators = ranked_indicators
        else:
            raw = self._calculate_raw_metrics(df, sector_info)
            indicators = {k: clip(v, 0.0, 1.0) for k, v in raw.items()}
        strength_score = self._calc_strength_score(indicators)

        # 1.5) 同花顺热度加成（辅助维度：高热度板块获得情绪加成）
        if ths_hot_sectors:
            sector_name = sector_info.get("name", "")
            heat_value = ths_hot_sectors.get(sector_name, 0.0)
            if heat_value >= 100000:
                heat_bonus = 5.0
            elif heat_value >= 60000:
                heat_bonus = 3.0
            elif heat_value > 0:
                heat_bonus = 1.0
            else:
                heat_bonus = 0.0
            if heat_bonus:
                strength_score = min(100.0, strength_score + heat_bonus)
                logger.debug(f"[Node 2] {sector_name} 热度加成: +{heat_bonus} (热度={heat_value:.0f})")

        # 2) RRG 四象限分类
        rrg = self._compute_rrg(strength_score, prev_trend, all_scores_today)

        # 3) 启动信号（仅诊断）
        launch = self._detect_launch_signal(df, sector_info, market_direction=market_direction)

        # 4) 相位时间输入 → 一次过热 → 破位输入 → 相位转移 → 风险状态
        trade_date = as_of or date.today()
        calendar = self._lifecycle_calendar or []
        r5_pct = sector_info.get("r5_pct")
        trend_window = self._measure_trend_window(df, r5_pct=r5_pct)
        prev_lc = lifecycle_state_from_prev_trend(prev_trend)
        legacy_state = (prev_trend or {}).get("state")
        legacy_wave_start = (prev_trend or {}).get("wave_start_date")
        legacy_mainline_days = (prev_trend or {}).get("mainline_days")
        # 时间输入只用 anchor/日历（不含当日风险判定，避免与 break_signals 循环）
        # bar_complete 由编排器按业务日与当前时刻计算：盘中 False 仅推进日历年龄，
        # 不把未收盘 bar 当完整观测（用户裁决 2026-11-10）。
        seed = build_lifecycle_evidence(
            trade_date,
            bar_complete=bar_complete,
            trend_window=trend_window,
            r5_pct=r5_pct,
            vol20_pct=vol20_pct,
            strength=strength_score,
            rrg_quadrant=rrg.quadrant,
            legacy_state=legacy_state,
            legacy_wave_start=legacy_wave_start,
            legacy_mainline_days=legacy_mainline_days,
        )
        prev_phase, next_age = phase_age_inputs(prev_lc, seed, calendar)
        overheat = self._detect_overheat_signal(
            df, sector_info,
            prev_trend=prev_trend,
            lifecycle_phase=prev_phase,
            episode_age=next_age,
        )
        if overheat.severity > 0.3:
            logger.info(
                f"[Overheat] {sector_info.get('name', '?')}: "
                f"severity={overheat.severity:.3f} ({overheat.level}), "
                f"D7_leader={overheat.leader_score:.2f}, D8_fatigue={overheat.fatigue_score:.2f}, "
                f"D9_chase={overheat.chase_score:.2f}, "
                f"D1_div={overheat.divergence_score:.2f}, D2_vol={overheat.volume_divergence_score:.2f}, "
                f"D3_breadth={overheat.breadth_score:.2f}"
            )

        price_chg_5d, above_ma20, high20_pos, overheat_level = self._compute_break_signals(
            df, sector_info,
            prev_trend=prev_trend,
            lifecycle_phase=prev_phase,
            overheat=overheat,
        )
        trajectory = (prev_trend or {}).get("strength_trajectory") or []
        prev_score = trajectory[-1] if trajectory else strength_score
        score_drop = float(prev_score - strength_score)
        is_defensive = self._check_defensive(sector_info, market_context, df, strength_score)
        lifecycle_evidence = build_lifecycle_evidence(
            trade_date,
            bar_complete=bar_complete,
            trend_window=trend_window,
            r5_pct=r5_pct,
            vol20_pct=vol20_pct,
            strength=strength_score,
            rrg_quadrant=rrg.quadrant,
            overheat_level=overheat_level,
            break_signals={
                "price_chg_5d": price_chg_5d,
                "above_ma20": above_ma20,
                "high20_pos": high20_pos,
                "overheat_level": overheat_level,
                "score_drop": score_drop,
            },
            score_drop=score_drop,
            is_defensive=is_defensive,
            legacy_state=legacy_state,
            legacy_wave_start=legacy_wave_start,
            legacy_mainline_days=legacy_mainline_days,
        )
        lifecycle_state = self._classify_lifecycle_state(prev_lc, lifecycle_evidence, calendar)
        route_state = self._apply_lifecycle_state_machine(lifecycle_state, lifecycle_evidence)
        # 保留全量原始相位（含 neutral/dormant），供持久化继承 anchor——
        # 临时 neutral 不得丢锚，否则次日重走 bootstrap
        self._raw_lifecycle_by_code[sector_info["code"]] = lifecycle_state
        # 相位标量随 indicators 落盘：launch_watch 与归档需要 r5/r10/分位原值
        for _key, _val in (
            ("lifecycle_r5", trend_window.get("r5")),
            ("lifecycle_r10", trend_window.get("r10")),
            ("lifecycle_r5_pct", trend_window.get("r5_pct")),
            ("lifecycle_high20_dist", trend_window.get("high20_dist")),
        ):
            if _val is not None:
                indicators[_key] = float(_val)

        tier = self._classify_mainline_tier(sector_info, indicators)
        break_signals = {
            "price_chg_5d": round(float(price_chg_5d), 4) if price_chg_5d is not None else None,
            "above_ma20": above_ma20,
            "high20_pos": round(float(high20_pos), 4) if high20_pos is not None else None,
            "overheat_level": overheat_level,
            "score_drop": round(float(score_drop), 2),
        }

        # 5) 低位吸筹分（6 维口径；只作为特征/观察，不路由）
        if is_defensive:
            accumulation_score: Optional[float] = 0.0
        else:
            accumulation_score = round(
                self._compute_ambush_score_v2(df, indicators, rrg, strength_score, prev_trend), 2,
            )
        indicators["accumulation_score"] = accumulation_score

        # 6) 生命周期事实（全量输出：dormant 也带 data_status/anchor，Node 6 自行取用）
        lifecycle: Optional[LifecycleInfo] = None
        if lifecycle_state is not None:
            lifecycle = LifecycleInfo(
                phase=map_lifecycle_phase(lifecycle_state.phase),
                days_since_launch=lifecycle_state.phase_age,
                thresholds={
                    "launch_end": LAUNCH_END,
                    "expansion_end": EXPANSION_END,
                    "mature_floor": MATURE_FLOOR,
                },
                continuous_phase=lifecycle_state.phase,
                anchor_date=lifecycle_state.anchor_date,
                phase_dwell=lifecycle_state.phase_dwell,
                healthy_days=lifecycle_state.healthy_days,
                weak_days=lifecycle_state.weak_days,
                transition_reason=lifecycle_state.transition_reason,
                data_status=lifecycle_state.data_status,
                time_weight=lifecycle_weight(lifecycle_state),
                launch_score=lifecycle_evidence.launch_score if lifecycle_evidence else None,
            )

        # 7) 标签（风险 / 车道提示 / 分组层级）
        risk, lane_hint, tier_hint = derive_labels(
            route_state=route_state,
            lifecycle=lifecycle_state,
            is_defensive=is_defensive,
            accumulation_score=accumulation_score,
            tier=tier,
        )

        # 8) MEG 层1信号：动能衰竭三态（§7.3，零新增数据——复用 prev_trend.momentum_trajectory）
        momentum_state, rs_mom_decay_2d = self._compute_momentum_state(rrg, prev_trend)

        # 9) G-A2 位置安全带三标量（close/high20/ma20）随 SectorDetail 落归档，
        # 选股侧 `_build_sector_kline_lookup` 改读此处，不再依赖 SectorDetail.klines
        indicators.update(self._compute_position_scalars(df))

        # 10) 2026-11-18 短名单主键：60 日乖离原始值（审计键 c_ma60_bias）。
        # 不足 60 根保留缺失，Node 6 主键路径回退旧融合，不伪造 0。
        ma60_bias = self._calc_ma60_bias(df)
        if ma60_bias is not None:
            indicators["ma60_bias"] = ma60_bias

        return SectorDetail(
            code=sector_info["code"],
            name=sector_info["name"],
            strength_score=round(strength_score, 1),
            indicators=indicators,
            lifecycle=lifecycle,
            risk=risk,
            lane_hint=lane_hint,
            tier_hint=tier_hint,
            is_defensive=is_defensive,
            today_change=sector_info.get("today_change"),
            coherence_score=sector_info.get("coherence_score"),
            frame_group=sector_info.get("frame_group"),
            overheat_severity=overheat.severity,
            rrg=rrg,
            momentum_state=momentum_state,
            rs_mom_decay_2d=rs_mom_decay_2d,
            break_signals=break_signals,
            launch_signal=LaunchSignal(**launch) if launch.get("triggered") else None,
        )

    @staticmethod
    def _early_market_direction(sectors_raw: list[dict]) -> str:
        """提前计算市场方向（基于原始板块 dict 的 T-0 涨跌幅）。

        在逐板块分析前调用，用于 Regime-Dependent P0 门槛。
        逻辑与 _classify_market_direction 相同，但操作 dict 而非 SectorDetail。
        """
        with_data = [s for s in sectors_raw if s.get("today_change") is not None]
        if not with_data:
            return "分化"

        up = sum(1 for s in with_data if s["today_change"] > 0)
        down = sum(1 for s in with_data if s["today_change"] < 0)
        total = len(with_data)

        if up / total > 0.6:
            return "普涨"
        elif down / total > 0.6:
            return "普跌"
        return "分化"

    @staticmethod
    def _classify_market_direction(sectors: list[SectorDetail]) -> str:
        """市场方向: 普涨(>60%上涨) / 普跌(>60%下跌) / 分化。

        使用 T-0 真实涨跌幅（today_change），而非百分位排名（price_momentum）。
        百分位排名值域 [0,1]，>0.2 永远 ≈80% 满足，导致永远输出"普涨"。
        """
        # 仅统计有真实涨跌幅数据的板块
        with_data = [s for s in sectors if s.today_change is not None]
        if not with_data:
            return "分化"

        up = sum(1 for s in with_data if s.today_change > 0)
        down = sum(1 for s in with_data if s.today_change < 0)
        total = len(with_data)

        if up / total > 0.6:
            return "普涨"
        elif down / total > 0.6:
            return "普跌"
        return "分化"

    @staticmethod
    def _fallback_reasoning(ctx: SectorContext) -> str:
        """降级 reasoning（LLM 不可用时使用；v2 按车道/诊断描述）。"""
        parts = []
        if ctx.data_quality.degradation_summary:
            parts.append(f"[数据] {ctx.data_quality.degradation_summary}")
        lanes = {"mainline": [], "launch": [], "ambush": [], "cooling": [], "exhausted": [], "defensive": []}
        for detail in ctx.features:
            if detail.lane_hint in lanes:
                lanes[detail.lane_hint].append(detail.name)
        for lane, label in (
            ("mainline", "主线板块"),
            ("launch", "启动兜底"),
            ("ambush", "埋伏观察"),
            ("cooling", "高位降温"),
            ("exhausted", "衰竭板块"),
            ("defensive", "防守方向"),
        ):
            if lanes[lane]:
                names = lanes[lane]
                preview = "、".join(names[:10])
                if len(names) > 10:
                    preview = f"{preview} 等共 {len(names)} 个"
                parts.append(f"{label}: {preview}。")
        if ctx.theme_families:
            families_str = "、".join(
                f"{f.family_name}({f.theme_status})" for f in ctx.theme_families[:3]
            )
            parts.append(f"主线家族: {families_str}。")
        if ctx.industry_top:
            top_names = "、".join(d.name for d in ctx.industry_top[:3])
            parts.append(f"行业 Top: {top_names}。")
        parts.append(
            f"特征 {len(ctx.features)} 个，候选宇宙 {len(ctx.candidate_universe)} 个（不截断）。"
        )
        parts.append(f"市场方向: {ctx.market_direction}。")
        if ctx.notes:
            parts.extend(ctx.notes)
        return " ".join(parts)

    def _mock_output(self) -> SectorContext:
        """Mock 输出（node2.v2：特征行 + 候选宇宙 + 诊断）。"""
        ai_chip = SectorDetail(
            code="BK1144", name="AI芯片",
            strength_score=82.5,
            indicators={
                "price_momentum": 0.82, "turnover_expansion": 0.75,
                "relative_strength": 0.80, "breadth_health": 0.70,
                "accumulation_score": 0.0,
            },
            launch_signal=LaunchSignal(
                triggered=True, level="strong_launch", score=0.82,
                dimensions={
                    "consolidation": 0.85, "volume_expansion": 0.90,
                    "price_strength": 0.75, "trend_alignment": 0.80,
                    "breadth": 0.80,
                },
            ),
            lifecycle=LifecycleInfo(
                phase="acceleration", days_since_launch=12,
                thresholds={"launch_end": 7, "expansion_end": 30, "mature_floor": 60},
                continuous_phase="expansion", data_status="ok",
            ),
            risk="normal", lane_hint="mainline", tier_hint="A",
            frame_group="AI科技",
        )
        robot = SectorDetail(
            code="BK1145", name="人形机器人",
            strength_score=75.0,
            indicators={
                "price_momentum": 0.70, "turnover_expansion": 0.65,
                "relative_strength": 0.60, "breadth_health": 0.55,
                "accumulation_score": 0.0,
            },
            lifecycle=LifecycleInfo(
                phase="launch", days_since_launch=3,
                continuous_phase="launch", data_status="ok",
            ),
            risk="normal", lane_hint="launch", tier_hint="B",
            frame_group="机器人",
        )
        exhausted = SectorDetail(
            code="BK1146", name="算力",
            strength_score=45.0,
            indicators={
                "price_momentum": 0.30, "turnover_expansion": 0.25,
                "relative_strength": 0.35, "breadth_health": 0.40,
                "accumulation_score": 0.0,
            },
            lifecycle=LifecycleInfo(
                phase="mature_exhausted", days_since_launch=45,
                continuous_phase="decline", data_status="ok",
            ),
            risk="exhausted", lane_hint="exhausted", tier_hint="A",
            frame_group="AI科技",
        )
        ambush = SectorDetail(
            code="BK1147", name="半导体设备",
            strength_score=55.0,
            indicators={
                "price_momentum": 0.50, "turnover_expansion": 0.55,
                "relative_strength": 0.45, "breadth_health": 0.50,
                "accumulation_score": 0.42,
            },
            risk="normal", lane_hint="ambush",
            frame_group="AI科技",
        )

        return SectorContext(
            features=[ai_chip, robot, exhausted, ambush],
            candidate_universe=sorted(d.code for d in (ai_chip, robot, exhausted, ambush)),
            diagnostics=Node2Diagnostics(
                launch_watch=[{
                    "code": robot.code, "name": robot.name,
                    "continuous_phase": "launch", "lane_hint": "launch",
                    "in_output": True, "dropped_reason": None,
                }],
                accumulation_watch=[{
                    "code": ambush.code, "name": ambush.name,
                    "accumulation_score": 0.42, "lane_hint": "ambush",
                }],
                top_by_strength=[{
                    "code": ai_chip.code, "name": ai_chip.name, "strength": 82.5,
                }],
            ),
            market_direction="分化",
            reasoning=(
                "[Mock] AI芯片主升、人形机器人启动兜底、算力已衰竭、半导体设备处于埋伏观察。"
            ),
            data_quality=DataQuality(
                available_fields=["sector_kline", "sector_constituents"],
                missing_fields=[],
            ),
        )
