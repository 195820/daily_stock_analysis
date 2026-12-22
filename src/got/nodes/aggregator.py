# -*- coding: utf-8 -*-
"""Node 6 聚合薄壳（v5-defensive 唯一核心）。

职责边界（2026-12-09 收口）：
- Level 0 全局 regime：`src.got.node6.regime`
- Level 1/2 防御选择与组合仓位：`src.got.node6.v5_defensive`
- 语义核验：`src.got.node6.semantic_verify`（由 v5 的 verify_fn 回调驱动）
- 本文件只负责：把 5 个 context 喂给 v5、拆分类别、组装 UnifiedContext、
  落上下文/EMA/监控，以及保留下游与离线脚本仍在消费的纯查表工具。

v2/v3 选择主干、A6 glue、埋伏通道/蓄水池、T3 仲裁、跨节点共振、4b 市场结构、
家族簇/续航/FTS 已全部退役；相关 UnifiedContext 字段保持安全空默认。
"""

import hashlib
import json
import logging
import math
import os
from datetime import date
from typing import Any, Optional

from src.got.catalyst_config import (
    GOT_REGIME_JUMP_PENALTY,
    GOT_REGIME_JUMP_SHADOW,
)
from src.got.indicators import clip
from src.got.node6 import flow_lookup
from src.got.node6.policy import (
    POLICY_VERSION_V5_DEFENSIVE,
    load_node6_v5_policy,
)
from src.got.node6.regime import (
    apply_regime_jump_model,
    apply_regime_state_machine,
    build_news_override,
    compute_market_regime,
    compute_regime_jump_shadow,
)
from src.got.node6.v5_defensive import (
    V5Result,
    build_artifact_payload,
    build_v5_defensive,
    load_previous_board_memory,
    write_defensive_artifact,
)
from src.got.persistence import (
    EMA_MAX_DAYS,
    compute_ema_stats_from_daily,
    load_ema_baseline,
    save_current_context,
    save_ema_baseline,
)
from src.got.schemas import (
    CapitalContext,
    CatalystEvent,
    DataQuality,
    MarketContext,
    MarketRegime,
    NewsContext,
    SectorContext,
    SectorIntel,
    SentimentContext,
    UnifiedContext,
)
import src.got.board_aliases as board_aliases

logger = logging.getLogger(__name__)


class AggregatorNode:
    """Node 6 薄壳：v5-defensive 输入输出装配。"""

    def __init__(self, use_mock: bool = True, got_runtime=None):
        self.use_mock = use_mock
        self.got_runtime = got_runtime
        # Phase 2 / 归档脚本读取的旁挂字段：A6 已退役，保持空语义。
        self._semantic_relations: dict = {}
        self._last_glue = None
        self._v5_result: Optional[V5Result] = None
        self._run_date: Optional[date] = None
        self._replay_mode: bool = False

    async def run(
        self,
        market: MarketContext,
        sector: SectorContext,
        capital: CapitalContext,
        news: NewsContext,
        sentiment: SentimentContext,
        *,
        replay_mode: bool = False,
        run_date: Optional[date] = None,
        holdings=None,
        narrative_context=None,
    ) -> UnifiedContext:
        """执行 v5-defensive 聚合。

        `replay_mode=True` 时不写状态机/归档/EMA/监控/防御产物，零持久化副作用。
        `holdings` 仅用于持仓旁路（watch_alerts + holding 角色的 SectorIntel）。
        """
        if self.use_mock:
            logger.info("[Node 6] 使用 mock 数据")
            return self._mock_output()

        today = run_date or date.today()
        self._run_date = today
        self._replay_mode = replay_mode
        logger.info("[Node 6] 开始 v5-defensive 聚合" + ("（replay_mode）" if replay_mode else ""))

        # ── Level 0: 全局 regime ──
        regime = compute_market_regime(market, sector, capital, news, sentiment)
        if replay_mode:
            logger.info("[Node 6] replay_mode=true，跳过 regime 状态机")
        elif os.getenv("DISABLE_REGIME_STATE_MACHINE", "").lower() == "true":
            logger.info("[Node 6] DISABLE_REGIME_STATE_MACHINE=true，跳过状态机")
        elif GOT_REGIME_JUMP_PENALTY:
            regime = apply_regime_jump_model(regime)
        else:
            regime = apply_regime_state_machine(regime, today=today)

        # #14 ④ jump 影子：只算只落盘，回放与生产 jump 模型下都不跑。
        if GOT_REGIME_JUMP_SHADOW and not replay_mode and not GOT_REGIME_JUMP_PENALTY:
            try:
                compute_regime_jump_shadow(regime, today)
            except Exception as exc:  # noqa: BLE001 — 影子旁路失败不阻塞主链
                logger.warning("[Node 6] jump 影子计算失败（已忽略）: %s", exc)

        # ── Level 1/2: v5-defensive 选择 + 组合仓位 ──
        result = self._build_v5_result(
            sector, capital, news, sentiment, market, regime,
            holdings=holdings, as_of=today,
        )
        if result.meta.get("status") == "missing_supply":
            raise RuntimeError(
                "[Node 6][v5] defensive_supply 缺失：先运行 "
                "`python scripts/build_defensive_supply.py --date YYYY-MM-DD`"
            )

        confirmed: list[SectorIntel] = []
        holdings_intel: list[SectorIntel] = []
        for intel in result.intels:
            if getattr(intel, "sector_role", None) == "holding":
                holdings_intel.append(intel)
            else:
                confirmed.append(intel)

        # ── 仓位与信号 ──
        final_position = float(result.position_limit)
        override = build_news_override(
            news, getattr(market, "position_limit", final_position),
        )
        if override is not None and override.overridden_position_limit is not None:
            final_position = min(final_position, override.overridden_position_limit)
        unified_signal = {"bull": "bullish", "bear": "bearish"}.get(
            regime.regime, "cautious",
        )
        actionable = [i for i in result.intels if i.classification == "actionable"]
        overall_confidence = (
            sum(float(i.confidence) for i in actionable) / len(actionable)
            if actionable else 0.3
        )

        meta = result.meta or {}
        board_identity = [
            {
                "code": intel.sector_code,
                "name": intel.sector_name,
                "family": intel.frame_group,
                "aliases": [],
            }
            for intel in result.intels
        ]

        unified = UnifiedContext(
            status="normal",
            unified_signal=unified_signal,
            overall_confidence=clip(overall_confidence, 0.0, 1.0),
            final_position_limit=clip(final_position, 0.0, 1.0),
            contradictions=[],
            common_root_cause=None,
            news_override=override,
            temporal_inconsistencies=[],
            key_risks=self._collect_key_risks(news, result.watch_alerts),
            key_opportunities=self._collect_key_opportunities(result.intels),
            concept_suggestions=getattr(news, "concept_suggestions", None) or [],
            reasoning=self._build_reasoning(regime, result),
            data_quality=self._build_data_quality(
                market, sector, capital, news, sentiment, result,
            ),
            market_regime=regime,
            llm_refinement_used=False,
            ema_baseline=None,
            confirmed_sectors=confirmed,
            holdings_intel=holdings_intel,
            narrative_context=narrative_context,
            node6_policy_version=POLICY_VERSION_V5_DEFENSIVE,
            node6_v3_meta=None,
            node6_v5_meta={**meta, "watch_alerts": result.watch_alerts},
            board_identity=board_identity,
            capital_position=self._build_capital_position_context(capital),
            capital_game_view=self._build_capital_game_view(capital),
            glue_consumed=False,
            glue_status="a6_retired",
            # ── 退役字段：保持安全空默认，Phase 2/归档按空值降级 ──
            ambush_pool=[],
            ambush_reservoir=[],
            ambush_veto_log=[],
            ambush_gate_funnel=None,
            ambush_reservoir_overflow=None,
            crowded_families=[],
            mainline_endurance=[],
            family_suppression=[],
            cross_node_signals=[],
            capital_divergence=None,
            market_theme=None,
        )

        if replay_mode:
            logger.info("[Node 6] replay_mode: 跳过 _save_context / EMA 回写 / _update_monitoring")
        else:
            self._save_context(unified, regime, confirmed, today)
            updated_ema = load_ema_baseline()
            if updated_ema:
                unified.ema_baseline = updated_ema.get("regime_score")
            self._update_monitoring(regime, capital, sentiment, [])

        logger.info(
            "[Node 6] 聚合完成 — regime=%s, 信号=%s, 仓位=%.0f%%, actionable=%d, 持仓告警=%d",
            regime.regime, unified.unified_signal, unified.final_position_limit * 100,
            len(actionable), len(result.watch_alerts),
        )
        return unified

    # =========================================================================
    # v5-defensive 装配
    # =========================================================================

    def _build_v5_result(
        self,
        sector: SectorContext,
        capital: CapitalContext,
        news: NewsContext,
        sentiment: SentimentContext,
        market: MarketContext,
        regime: MarketRegime,
        *,
        holdings: Any,
        as_of: date,
    ) -> V5Result:
        """调用唯一 v5 核心；回放不核验、不落产物，生产 fail-closed 核验。"""
        policy = load_node6_v5_policy()
        replay_mode = bool(getattr(self, "_replay_mode", False))
        verify_fn = None
        if not replay_mode:
            async def _verify(prompt: str) -> str:
                return await self._call_llm_async(
                    prompt,
                    temperature=0.0,
                    max_tokens=8000,
                    max_retries=1,
                    call_type="node6.v5_semantic_verify",
                    timeout=90.0,
                    raise_on_truncation=True,
                )

            verify_fn = _verify

        previous_memory = None
        try:
            previous_memory = load_previous_board_memory(as_of)
        except Exception as exc:  # noqa: BLE001 — 跨日记忆读取失败不阻塞主链
            logger.warning("[Node 6][v5] 读取跨日板块记忆失败（已忽略）: %s", exc)
            previous_memory = None

        result = build_v5_defensive(
            supply=getattr(sector, "defensive_supply", None),
            features=getattr(sector, "features", None),
            holdings=self._holdings_rows(holdings),
            news=news,
            capital=capital,
            sentiment=sentiment,
            market=market,
            regime=regime,
            sector_tiers=getattr(sector, "sector_tiers", None),
            ths_hot_sectors=getattr(sector, "ths_hot_sectors", None),
            as_of=as_of,
            policy=policy,
            verify_fn=verify_fn,
            enforce_verify=not replay_mode,
            pull_ledger=not replay_mode,
            previous_memory=previous_memory,
        )
        self._v5_result = result

        if not replay_mode:
            try:
                write_defensive_artifact(
                    as_of, build_artifact_payload(result, as_of=as_of),
                )
            except Exception as exc:  # noqa: BLE001 — 归档旁路失败不阻塞决策
                logger.warning("[Node 6][v5] 防御产物落盘失败（已忽略）: %s", exc)

        logger.info(
            "[Node 6][v5] status=%s actionable=%s watch=%s excluded=%s capital=%s verify=%s",
            result.meta.get("status"),
            (result.meta.get("counts") or {}).get("actionable"),
            (result.meta.get("counts") or {}).get("watch"),
            len(result.meta.get("excluded") or {}),
            result.meta.get("capital_state_mode"),
            (result.meta.get("verify") or {}).get("status"),
        )
        return result

    @staticmethod
    def _holdings_rows(holdings: Any) -> list[Any]:
        """HoldingsContext → positions 列表；也接受显式 list/tuple。"""
        if holdings is None:
            return []
        positions = getattr(holdings, "positions", None)
        if positions is not None:
            return list(positions)
        if isinstance(holdings, (list, tuple)):
            return list(holdings)
        return []

    # =========================================================================
    # 汇总辅助（键风险/机会/推理/数据质量）
    # =========================================================================

    @staticmethod
    def _collect_key_risks(news: NewsContext, watch_alerts: list[dict]) -> list[str]:
        """消息面风险 + 持仓告警（alert/reduce）去重后最多 8 条。"""
        risks: list[str] = [str(r) for r in (getattr(news, "key_risks", None) or [])[:4]]
        for alert in watch_alerts or []:
            level = str(alert.get("level") or "").lower()
            if level not in ("alert", "reduce"):
                continue
            name = alert.get("name") or alert.get("code") or "?"
            reasons = [str(r) for r in (alert.get("reasons") or []) if r]
            detail = "; ".join(reasons) if reasons else level
            risks.append(f"[持仓{level}] {name}: {detail}")

        deduped: list[str] = []
        for risk in risks:
            text = str(risk).strip()
            if text and text not in deduped:
                deduped.append(text)
        return deduped[:8]

    @staticmethod
    def _collect_key_opportunities(intels: list[SectorIntel]) -> list[str]:
        """actionable 板块名单（最多 8 条）。"""
        return [
            f"确认板块: {intel.sector_name}（score={intel.composite_score:.0f}）"
            for intel in intels
            if intel.classification == "actionable"
        ][:8]

    @staticmethod
    def _build_reasoning(regime: MarketRegime, result: V5Result) -> str:
        """详细中文推理：输入/门控、排除原因、候选判定链与持仓告警。

        该文本同时进入 `UnifiedContext.reasoning` 与 `reasoning.md` 的
        「Node 6 聚合研判」段。v5-defensive 的“内部逻辑”必须可复盘：
        孔径/资金门控、Step5/家族裁剪、排除原因、每个候选的判定链都要出现，
        不能只留分类计数。
        """
        from collections import Counter

        meta = result.meta or {}
        counts = meta.get("counts") or {}
        verify = meta.get("verify") or {}
        intels = list(result.intels or [])
        alerts = list(result.watch_alerts or [])
        excluded = meta.get("excluded") or {}
        woken = list(meta.get("woken_dormant") or [])
        soft = list(meta.get("soft_downgrade") or [])
        policy = meta.get("policy_snapshot") or {}
        timeline = meta.get("event_timeline") or {}
        ledger_pull = meta.get("ledger_pull") or {}

        def _pct(value: object) -> str:
            try:
                return f"{float(value):.0%}"
            except (TypeError, ValueError):
                return "—"

        def _fmt(value: object) -> str:
            text = str(value or "").strip()
            return text or "—"

        level_counts: dict[str, int] = {"alert": 0, "reduce": 0, "hold": 0}
        for alert in alerts:
            level = str(alert.get("level") or "").lower()
            if level in level_counts:
                level_counts[level] += 1

        def _normalize_exclude_reason(raw: object) -> str:
            text = str(raw or "").strip()
            # 去掉每板独立的 negative_alert hash 后缀，使同主题负向事件归并计数
            if "; negative_alert:" in text:
                text = text.split("; negative_alert:", 1)[0].strip()
            return text or "unknown"

        normalized_excluded: dict[str, str] = {
            str(code): _normalize_exclude_reason(value)
            for code, value in excluded.items()
        }
        exclude_reasons = Counter(normalized_excluded.values())
        verify_labels = Counter(
            str(getattr(intel, "verify_label", "") or "none") for intel in intels
        )
        layer3_zscore_available = int(meta.get("layer3_zscore_available") or 0)
        layer3_zscore_total = int(meta.get("layer3_zscore_total") or 0)
        name_by_code = {
            str(getattr(intel, "sector_code", "") or ""): str(
                getattr(intel, "sector_name", "") or ""
            )
            for intel in intels
            if getattr(intel, "sector_code", None)
        }

        cap_desc = ""
        actionable_cap = meta.get("actionable_cap")
        actionable_cap_trimmed = int(meta.get("actionable_cap_trimmed") or 0)
        if actionable_cap:
            cap_desc = f"；确认封顶 Top {actionable_cap}（裁剪 {actionable_cap_trimmed}）"

        lines = [
            f"[Node 6 v5-defensive] regime={regime.regime}，"
            f"risk_budget={regime.risk_budget:.2f}，"
            f"position_limit={float(result.position_limit):.0%}",
            "",
            "### 输入与门控",
            (
                f"- 孔径: {meta.get('aperture_size', 0)} 板块"
                f" = features {meta.get('features_size', 0)}"
                f" + 供数独有 {meta.get('supply_only_size', 0)}"
                f" + 持仓 {meta.get('holdings_size', 0)}"
                f"（持仓板 {meta.get('holdings_board_size', 0)}）"
            ),
            (
                f"- 分类: actionable {counts.get('actionable', 0)} / "
                f"caution {counts.get('caution', 0)} / watch {counts.get('watch', 0)} / "
                f"exclude {counts.get('exclude', len(excluded))}{cap_desc}"
            ),
            (
                f"- 资金: {meta.get('capital_state_mode', 'unknown')}"
                f"（覆盖 {_pct(meta.get('capital_coverage'))}，"
                f"状态 {meta.get('capital_state_size', '—')}，"
                f"capital_missing {len(meta.get('capital_missing') or [])}；"
                f"degraded={bool(meta.get('capital_degraded'))}）"
            ),
            (
                f"- 冰点: {bool(meta.get('ice_point'))}；"
                f"证据门槛 {meta.get('evidence_floor', 0)}；"
                f"Step5 {meta.get('step5_rule', '—')}"
                f"（probing cap {meta.get('step5_probing_cap', '—')}，"
                f"trimmed {meta.get('step5_probing_trimmed', 0)}）；"
                f"家族 cap {meta.get('family_cap', '—')}，"
                f"trimmed {meta.get('family_cap_trimmed', 0)}"
            ),
            (
                f"- 供数: status={meta.get('supply_status', '—')}；"
                f"layer3_zscore={layer3_zscore_available}/{layer3_zscore_total}；"
                f"as_of={meta.get('as_of', '—')}"
            ),
        ]
        if policy:
            lines.append(
                "- 策略: "
                f"distribution_risk_limit={policy.get('distribution_risk_limit', '—')}，"
                f"crowded_turnover_pct={policy.get('crowded_turnover_pct', '—')}，"
                f"min_healthy_members={policy.get('min_healthy_members', '—')}"
            )

        lines.extend(["", f"### 排除原因（{len(excluded)}）"])
        if exclude_reasons:
            for reason, count in exclude_reasons.most_common(10):
                samples = [
                    str(code)
                    for code, value in normalized_excluded.items()
                    if value == reason
                ][:4]
                suffix = f"（示例 {', '.join(samples)}）" if samples else ""
                lines.append(f"- `{reason}`: {count}{suffix}")
        else:
            lines.append("- 无排除记录")

        lines.extend(["", "### 唤醒 / 软降级 / 核验"])
        woken_preview = (
            ", ".join(str(x) for x in woken[:10])
            + (f" 等共 {len(woken)} 个" if len(woken) > 10 else "")
            if woken
            else "无"
        )
        soft_preview = (
            ", ".join(str(x) for x in soft[:10])
            + (f" 等共 {len(soft)} 个" if len(soft) > 10 else "")
            if soft
            else "无"
        )
        lines.append(f"- 唤醒 dormant: {woken_preview}")
        lines.append(f"- 软降级: {soft_preview}")
        lines.append(
            f"- 语义核验: {verify.get('status', 'n/a')}"
            f"（llm={verify.get('llm_status', 'n/a')}）；"
            f"标签 {dict(verify_labels.most_common())}"
        )
        lines.append(
            f"- 持仓告警: alert {level_counts['alert']} / "
            f"reduce {level_counts['reduce']} / hold {level_counts['hold']}"
        )
        for alert in alerts:
            lines.append(
                f"  · {alert.get('name', '')}({alert.get('code', '')}) "
                f"{alert.get('level', '')}: "
                f"{'；'.join(str(x) for x in (alert.get('reasons') or []))}"
            )

        if ledger_pull:
            lines.append(
                f"- 台账回拉: boards={ledger_pull.get('boards', '—')}，"
                f"evidence_rows={ledger_pull.get('evidence_rows', '—')}，"
                f"status={ledger_pull.get('status', '—')}"
            )

        actionable_intels = [
            intel for intel in intels if getattr(intel, "classification", "") == "actionable"
        ]
        caution_intels = [
            intel for intel in intels if getattr(intel, "classification", "") == "caution"
        ]
        watch_intels = [
            intel for intel in intels if getattr(intel, "classification", "") == "watch"
        ]

        lines.extend(["", f"### 确认板块明细（{len(actionable_intels)}）"])
        if not actionable_intels:
            lines.append("- 当日无确认板块")
        for idx, intel in enumerate(actionable_intels, start=1):
            name = _fmt(getattr(intel, "sector_name", ""))
            code = _fmt(getattr(intel, "sector_code", ""))
            score = getattr(intel, "composite_score", 0.0)
            confidence = getattr(intel, "confidence", 0.0)
            rank = getattr(intel, "selection_rank", None) or idx
            verify_label = _fmt(getattr(intel, "verify_label", ""))
            lines.append(
                f"- **#{rank} {name}（{code}）** "
                f"score={float(score):.0f} conf={_pct(confidence)} verify={verify_label}"
            )
            tech_card = _fmt(getattr(intel, "tech_supply_card", ""))
            if tech_card != "—":
                lines.append(f"  - 技术: {tech_card}")
            cap_card = _fmt(getattr(intel, "capital_game_card", ""))
            if cap_card != "—":
                lines.append(f"  - 资金: {cap_card}")
            board_events = timeline.get(code) if isinstance(timeline, dict) else None
            if isinstance(board_events, list) and board_events:
                ev_text = " / ".join(str(item) for item in board_events[:2])
                lines.append(f"  - 催化: {ev_text}")
            crowd_tag = _fmt(getattr(intel, "crowding_tag", ""))
            if crowd_tag != "—" and "THS未上榜" not in crowd_tag:
                lines.append(f"  - 热榜热度: {crowd_tag}")

        lines.extend(["", f"### 其他候选概览（caution {len(caution_intels)} / watch {len(watch_intels)}）"])
        if caution_intels:
            caution_names = [
                f"{_fmt(getattr(i, 'sector_name', ''))}({getattr(i, 'verify_label', None) or 'soft'})"
                for i in caution_intels[:12]
            ]
            suffix = f" 等共 {len(caution_intels)} 个" if len(caution_intels) > 12 else ""
            lines.append(f"- **caution**: {'、'.join(caution_names)}{suffix}")
        if watch_intels:
            watch_names = [
                _fmt(getattr(i, "sector_name", "")) for i in watch_intels[:12]
            ]
            suffix = f" 等共 {len(watch_intels)} 个" if len(watch_intels) > 12 else ""
            lines.append(f"- **watch**: {'、'.join(watch_names)}{suffix}")
        lines.append("- （全量入孔径明细与完整判定链见归档 `node6_v5_defensive.json`）")

        return "\n".join(lines)

    @staticmethod
    def _build_data_quality(
        market: MarketContext,
        sector: SectorContext,
        capital: CapitalContext,
        news: NewsContext,
        sentiment: SentimentContext,
        result: V5Result,
    ) -> DataQuality:
        """上下文可用性 + v5 供数降级摘要。"""
        available = ["market", "sector", "capital", "news", "sentiment"]
        failed: list[str] = []
        for name, ctx in (
            ("capital", capital), ("news", news), ("sentiment", sentiment),
        ):
            if getattr(ctx, "status", None) == "failed":
                failed.append(name)
                available.remove(name)

        missing: list[str] = []
        if getattr(sector, "defensive_supply", None) is None:
            missing.append("defensive_supply")
        meta = result.meta or {}
        if meta.get("capital_degraded") or meta.get("capital_state_mode") in (
            "engine_off", "silent_all",
        ):
            missing.append("capital_state_degraded")

        counts = meta.get("counts") or {}
        verify = meta.get("verify") or {}
        degradation_summary = (
            f"v5 status={meta.get('status', 'unknown')}"
            f" / capital={meta.get('capital_state_mode', 'unknown')}"
            f" / actionable={counts.get('actionable', 0)}"
            f" / verify={verify.get('status', 'n/a')}"
        )

        return DataQuality(
            available_fields=available,
            missing_fields=missing,
            fetch_failed_fields=failed,
            degradation_summary=degradation_summary,
        )

    # =========================================================================
    # 下游/离线脚本仍消费的纯查表工具（委托 node6.flow_lookup）
    # =========================================================================

    @staticmethod
    def _pct_rank(values: dict[str, float]) -> dict[str, float]:
        """同日横截面百分位（0-1，中点口径 `(k+0.5)/n`）。"""
        ordered = sorted(values.items(), key=lambda kv: kv[1])
        n = len(ordered)
        if n == 0:
            return {}
        return {key: (k + 0.5) / n for k, (key, _) in enumerate(ordered)}

    @staticmethod
    def _strip_generic_suffix(name: str) -> str:
        return flow_lookup.strip_generic_suffix(name)

    @staticmethod
    def _split_sector_name(name: str) -> list[str]:
        return flow_lookup.split_sector_name(name)

    @staticmethod
    def _match_sector(
        name: str,
        target: str,
        min_substr_len: int = 3,
    ) -> tuple[bool, str]:
        return flow_lookup.match_sector(name, target, min_substr_len=min_substr_len)

    @classmethod
    def _load_capital_flow_aliases(cls) -> dict[str, list[str]]:
        return flow_lookup.load_capital_flow_aliases()

    @classmethod
    def _lookup_flow_map(
        cls,
        sector_name: str,
        flow_map: dict,
    ) -> tuple[Optional[float], Optional[str]]:
        return flow_lookup.lookup_flow_map(sector_name, flow_map)

    @staticmethod
    def _major_event_id(me) -> str:
        """Node 4 事件的稳定 id：优先已持久化 event_id，旧归档回退标题哈希。"""
        persisted = str(getattr(me, "event_id", "") or "").strip()
        if persisted:
            return persisted
        title = str(getattr(me, "title", "") or "").strip()
        return f"major_{hashlib.md5(title.encode('utf-8')).hexdigest()[:12]}"

    @staticmethod
    def _glue_strip_event(ev: CatalystEvent) -> dict:
        """事件去冗余（§5.2）：剥除 4 个可由其他字段派生的字段；附逻辑事件键。"""
        return {
            "event_id": ev.event_id,
            "logical_event_key": f"{ev.source}:{board_aliases.normalize_sector_name(ev.source_news or ev.title)}",
            "event_date": str(ev.event_date),
            "event_type": ev.event_type,
            "title": ev.title,
            "sector": ev.sector,
            "impact_level": ev.impact_level,
            "direction": ev.direction,
            "confidence": ev.confidence,
            "source": ev.source,
            "affected_sectors": ev.affected_sectors,
            "source_news": ev.source_news,
        }

    @staticmethod
    def _build_relations_index(glue) -> dict[str, list[dict]]:
        """当日 in-memory glue → {board_code: [{event_id, direction}]} 索引。

        与当日 glue 索引消费端同构；glue 缺失/degraded/无 relations 时返回空索引
        （补挂恒 no-op）。护栏不变：direction 预筛、日历原值过闸。
        """
        index: dict[str, list[dict]] = {}
        for r in (getattr(glue, "relations", None) or []):
            code = str(getattr(r, "board_code", "") or "")
            eid = str(getattr(r, "event_id", "") or "")
            if code and eid:
                index.setdefault(code, []).append(
                    {"event_id": eid, "direction": str(getattr(r, "direction", "positive"))}
                )
        if index:
            logger.info(
                f"[relations补挂] 载入当日 glue relations: "
                f"({sum(len(v) for v in index.values())} 关系 / {len(index)} 板块)"
            )
        return index

    # =========================================================================
    # Node 3 消费视图（纯供数，零评分改动）
    # =========================================================================

    @staticmethod
    def _build_capital_game_view(capital: Optional[CapitalContext]) -> Optional[dict]:
        """Node 3 v2.0 板级资金状态 → Node 6 观测视图（零决策改动）。

        `board_capital_state` 为空/缺失 → None（旧归档与 Node 3 降级路径不产生该键）。
        排序确定性：top_confirming 按 pv_confirm_score/amt_share_delta_3d 降序，
        top_fading 按 amt_share_delta_3d/flow_ratio 升序，同值回退 board_code。
        """
        states = getattr(capital, "board_capital_state", None) or {}
        if not states:
            return None

        def _num(value) -> Optional[float]:
            if value is None:
                return None
            try:
                out = float(value)
            except (TypeError, ValueError):
                return None
            return out if math.isfinite(out) else None

        phase_counts: dict[str, int] = {}
        rows: list[dict] = []
        for board_code in sorted(str(code) for code in states):
            state = states.get(board_code)
            if state is None:
                continue
            layer1 = getattr(state, "layer1_flow", None) or {}
            layer2 = getattr(state, "layer2_game", None) or {}
            layer3 = getattr(state, "layer3_netflow", None) or {}
            phase = getattr(state, "capital_phase", None) or "silent"
            phase_counts[phase] = phase_counts.get(phase, 0) + 1
            rows.append({
                "board_code": board_code,
                "board_name": getattr(state, "board_name", "") or "",
                "capital_phase": phase,
                "position_game_tag": layer2.get("position_game_tag"),
                "amt_share_delta_3d": _num(layer1.get("amt_share_delta_3d")),
                "pv_confirm_score": _num(layer1.get("pv_confirm_score")),
                "flow_ratio": _num(layer3.get("flow_ratio")),
                "divergence_tag": layer3.get("divergence_tag"),
                "semantic_card": getattr(state, "semantic_card", "") or "",
            })

        def _confirm_key(row: dict) -> tuple:
            return (
                -(row["pv_confirm_score"] or 0.0),
                -(row["amt_share_delta_3d"] or 0.0),
                row["board_code"],
            )

        def _fade_key(row: dict) -> tuple:
            return (
                row["amt_share_delta_3d"] if row["amt_share_delta_3d"] is not None else 0.0,
                row["flow_ratio"] if row["flow_ratio"] is not None else 0.0,
                row["board_code"],
            )

        confirming = sorted(
            (r for r in rows if r["capital_phase"] == "confirming"), key=_confirm_key,
        )[:8]
        fading = sorted(
            (r for r in rows if r["capital_phase"] == "fading"), key=_fade_key,
        )[:8]
        alerts = [dict(a) for a in (getattr(capital, "holdings_capital_alerts", None) or []) if isinstance(a, dict)]
        alerts.sort(key=lambda a: (
            str(a.get("symbol") or ""),
            str(a.get("trigger") or ""),
            str(a.get("board_code") or ""),
        ))
        return {
            "migration_summary": getattr(capital, "migration_summary", None),
            "phase_counts": {k: phase_counts[k] for k in sorted(phase_counts)},
            "top_confirming": confirming,
            "top_fading": fading,
            "holdings_alerts": alerts,
            "data_quality_metrics": dict(getattr(capital, "data_quality_metrics", None) or {}),
        }

    @staticmethod
    def _build_capital_position_context(capital: Optional[CapitalContext]) -> Optional[dict]:
        """把 Node 3 的 `evidence.position` 压成 Node 6 可直读的紧凑视图。

        纯供数：不进 regime / 评分 / 仓位，只为让下游（Node 6 归档、Phase 2、
        A6 prompt 可选块）不必回拆 position 的原始结构。位置层与流向层日期不同，
        这里原样透出 `lag_trading_days`，避免调用方误把它们相减。
        """
        position = getattr(getattr(capital, "evidence", None), "position", None)
        if not position:
            return None
        summary = position.get("summary") or {}
        alignment = position.get("alignment") or {}
        boards = position.get("boards") or {}
        stocks = position.get("stocks") or {}

        keep = ("type", "stocks", "leverage_net", "leverage_balance",
                "institution_net", "hot_money_net", "block_trade_amount")

        def _board_rows(bucket: str, limit: int) -> list[dict]:
            rows = (boards.get(bucket) or {}).items()
            return [
                {"board": name, **{key: row.get(key) for key in keep}}
                for name, row in list(rows)[:limit]
            ]

        def _stock_activity(item: tuple[str, dict]) -> float:
            slot = item[1] or {}
            total = 0.0
            for key in ("leverage", "institution", "hot_money"):
                value = (slot.get(key) or {}).get("net")
                if value is not None:
                    total += abs(value)
            return total + abs((slot.get("block_trade") or {}).get("amount") or 0.0)

        stock_rows = []
        for code, slot in sorted(stocks.items(), key=_stock_activity, reverse=True)[:8]:
            stock_rows.append({
                "code": code,
                "name": (slot or {}).get("name", ""),
                "activity": round(_stock_activity((code, slot)), 4),
                "leverage_net": ((slot or {}).get("leverage") or {}).get("net"),
                "leverage_balance": ((slot or {}).get("leverage") or {}).get("balance"),
                "institution_net": ((slot or {}).get("institution") or {}).get("net"),
                "hot_money_net": ((slot or {}).get("hot_money") or {}).get("net"),
                "block_trade": ((slot or {}).get("block_trade") or {}).get("amount"),
            })

        return {
            "position_date": alignment.get("position_date"),
            "board_flow_date": alignment.get("board_flow_date"),
            "lag_trading_days": alignment.get("lag_trading_days"),
            "summary": summary,
            "boards_exclusive": _board_rows("exclusive", 8),
            "boards_overlapping": _board_rows("overlapping", 5),
            "stocks": stock_rows,
            "coverage": position.get("coverage") or {},
            "note": ("位置层(两融 T+1)与板块流向层不同日，禁止相减；"
                     "boards_exclusive 可加总，boards_overlapping 会重复计数"),
        }

    @staticmethod
    def _capital_position_prompt_block(capital: Optional[CapitalContext]) -> str:
        """资金类型方位 prompt 可选块（`GOT_NODE6_CAPITAL_POSITION_IN_PROMPT=1`，默认 0）。"""
        if os.environ.get("GOT_NODE6_CAPITAL_POSITION_IN_PROMPT", "0") != "1":
            return ""
        context = AggregatorNode._build_capital_position_context(capital)
        if not context or not context["boards_exclusive"]:
            return ""
        return (
            f"\n## 资金类型方位（{context['position_date']} 收盘，行业板；可加总）\n"
            + json.dumps(context["boards_exclusive"][:5], ensure_ascii=False, default=str)
            + f"\n> 与上方「资金流 3d」不同层：这是按资金类型（杠杆/机构/游资/大宗）拆分的行业方位，"
              f"日期 {context['position_date']}；与板块净额（{context['board_flow_date']}）不可相减。"
        )

    # =========================================================================
    # 持久化 / 监控 / LLM runtime（与旧实现逐字对齐）
    # =========================================================================

    def _save_context(
        self,
        unified: UnifiedContext,
        regime: MarketRegime,
        sectors: list[SectorIntel],
        today: date,
    ) -> None:
        """持久化 + 更新 EMA 基线"""
        # 1. 保存当日上下文
        regime_score_map = {"bull": 0.5, "transition": 0.0, "bear": -0.5}
        regime_score = regime_score_map.get(regime.regime, 0.0)

        context_dict = {
            "date": today.isoformat(),
            "unified_signal": unified.unified_signal,
            "overall_confidence": unified.overall_confidence,
            "final_position_limit": unified.final_position_limit,
            "regime": regime.regime,
            "regime_score": regime_score,
            "risk_budget": regime.risk_budget,
            "confirmed_sectors": [s.sector_name for s in sectors if s.classification == "actionable"],
        }
        try:
            save_current_context(context_dict, today)
            # WI-P2-9 跨日一致性断言（GOT_CONTEXT_CONSISTENCY，缺省 off）：
            # shadow/enabled 仅在此处追加观测，off 态不进入该分支 → 旧路径逐字节不变。
            _cc_mode = os.environ.get("GOT_CONTEXT_CONSISTENCY", "off").strip().lower()
            if _cc_mode in ("shadow", "enabled"):
                self._shadow_context_consistency(context_dict, today)
        except Exception as e:
            logger.warning(f"[Node 6] 上下文持久化失败: {e}")

        # 2. 更新 EMA 基线（按日幂等：daily_scores 字典覆盖式更新）
        try:
            prev_baseline = load_ema_baseline()

            # 初始化或迁移 daily_scores
            if prev_baseline is None:
                daily_scores = {}
            else:
                daily_scores = prev_baseline.get("daily_scores", {})
                # 冷启动兼容：旧文件无 daily_scores 时，用 regime_score/score_std 作种子
                if not daily_scores and prev_baseline.get("regime_score") is not None:
                    legacy_date = prev_baseline.get("last_updated", today.isoformat())
                    daily_scores[legacy_date] = prev_baseline["regime_score"]
                    logger.info(f"[Node 6] EMA 基线迁移：旧 regime_score 迁入 {legacy_date}")

            # 覆盖当天（末版为准）
            daily_scores[today.isoformat()] = regime_score

            # 落盘前按 N=EMA_MAX_DAYS 截断（保留最近 60 个交易日），防止无界增长。
            if len(daily_scores) > EMA_MAX_DAYS:
                for stale_date in sorted(daily_scores)[:-EMA_MAX_DAYS]:
                    del daily_scores[stale_date]

            new_score, new_std, sample_count = compute_ema_stats_from_daily(daily_scores)

            new_baseline = {
                "daily_scores": daily_scores,
                "regime_score": new_score,
                "score_std": new_std,
                "last_updated": today.isoformat(),
                "sample_count": sample_count,
            }

            save_ema_baseline(new_baseline)
        except Exception as e:
            logger.warning(f"[Node 6] EMA 基线更新失败: {e}")

    @staticmethod
    def _shadow_context_consistency(context_dict: dict, today: date) -> None:
        """WI-P2-9 shadow：JSON 上下文 actionable 板块 vs Node2 DB 主线族当日记录。

        只报警不改写；任何异常内部兜底，绝不向外抛出。
        """
        try:
            from src.got.persistence import (
                cross_day_consistency_diff,
                query_db_mainline_family_sector_names,
            )

            db_names = query_db_mainline_family_sector_names(today)
            diff = cross_day_consistency_diff(
                list(context_dict.get("confirmed_sectors") or []), db_names,
            )
            if diff["j_only"] or diff["db_only"]:
                logger.warning(
                    "[Node 6][P2-9 shadow] 跨日一致性差异: "
                    f"JSON有/DB主线族无={diff['j_only']}, "
                    f"DB主线族有/JSON无={diff['db_only']}"
                )
        except Exception as e:
            logger.warning(f"[Node 6][P2-9 shadow] 一致性断言异常（已吞）: {e}")

    def _ensure_runtime(self):
        """Lazily create the run runtime when a node is used outside the orchestrator."""
        from src.got.agent_runtime import ensure_runtime

        return ensure_runtime(self, getattr(self, "_run_date", None))

    async def _call_llm_async(
        self,
        prompt: str,
        *,
        temperature: float,
        max_tokens: int,
        max_retries: int = 3,
        call_type: str = "got_node6_unknown",
        timeout: float = 60.0,
        evidence_refs: Optional[list] = None,
        raise_on_truncation: bool = False,
    ) -> str:
        """异步 LLM 调用（统一 runtime：timeout/重试/usage/trace 一次收口）。

        返回空串表示本次任务失败；v5 语义核验按 fail-closed 处理。
        raise_on_truncation=True 时，max_tokens 截断抛出 RuntimeError("finish_reason=length")，
        与真实空响应（返回 ""）区分。
        """
        from src.got.catalyst_config import LLM_CALL_TIMEOUT_S

        runtime = self._ensure_runtime()
        effective_timeout = timeout if timeout > 0 else LLM_CALL_TIMEOUT_S
        step = await runtime.call_text(
            task_id=call_type,
            prompt=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            max_retries=max_retries,
            timeout=effective_timeout,
            evidence_refs=evidence_refs,
        )
        if step.status == "ok" and isinstance(step.output, str) and step.output.strip():
            return step.output.strip()
        if raise_on_truncation:
            finish_reason = getattr(step, "finish_reason", None)
            error_text = str(getattr(step, "error", "") or "")
            if finish_reason == "length" or error_text.startswith("finish_reason=length"):
                raise RuntimeError("finish_reason=length")
        if step.status == "failed":
            logger.warning("[Node 6] LLM 调用未成功（%s）: %s", call_type, step.error)
        return ""

    def _update_monitoring(
        self,
        regime: MarketRegime,
        capital: CapitalContext,
        sentiment: SentimentContext,
        cross_node_signals: list,
    ) -> None:
        """更新生产监控 JSON（Phase 6）。"""
        from src.got.persistence import save_monitoring

        # Node 1: regime 切换次数（从归档回读近 20 日统计）
        from src.got.persistence import load_regime_history
        try:
            regime_hist = load_regime_history(days=20)
            switch_count = sum(
                1 for i in range(1, len(regime_hist))
                if regime_hist[i][1] != regime_hist[i - 1][1]
            )
        except Exception:
            switch_count = getattr(regime, "transition_count", 0)

        # Node 3: 资金流非空率（Q5-1: 分母改为交集，删除 v!=0 误判）
        evidence = getattr(capital, "evidence", None)
        sector_flow = getattr(evidence, "sector_flow", None) or {}
        flow_5d_map = sector_flow.get("sector_flow_all_5d", {})
        flow_1d_map = sector_flow.get("sector_flow_all", {})
        common_keys = set(flow_5d_map.keys()) & set(flow_1d_map.keys())
        total_boards = max(len(common_keys), 1)
        non_null_5d = sum(1 for k in common_keys if flow_5d_map.get(k) is not None)
        flow_5d_rate = non_null_5d / total_boards

        # Node 3: 主线板块连续正流入天数平均值
        consistency_days_map = sector_flow.get("mainline_consistency_days", {})
        if isinstance(consistency_days_map, dict) and consistency_days_map:
            consistency_avg = sum(consistency_days_map.values()) / len(consistency_days_map)
        else:
            consistency_avg = 0.0

        # Node 5: 反向信号（今日是否触发，由 save_monitoring 维护 30 日窗口）
        stage_state = getattr(sentiment, "stage_state", None)
        contrarian_alert_today = bool(
            stage_state and getattr(stage_state, "contrarian_alert", False)
        )
        persistence_regime = getattr(sentiment, "persistence_regime", None)

        signal_counts: dict[str, int] = {}
        for sig in cross_node_signals:
            signal_type = getattr(sig, "signal_type", None)
            if signal_type:
                signal_counts[signal_type] = signal_counts.get(signal_type, 0) + 1

        try:
            save_monitoring(
                regime_dwell=getattr(regime, "dwell_days", 1),
                regime_switch_count_20d=switch_count,
                flow_5d_non_null_rate=flow_5d_rate,
                flow_5d_total_boards=total_boards,
                mainline_consistency_avg=consistency_avg,
                contrarian_alert_today=contrarian_alert_today,
                persistence_regime=persistence_regime,
                cross_node_signal_counts=signal_counts,
            )
        except Exception as e:
            logger.warning(f"[Node 6] 监控写入失败: {e}")

    # =========================================================================
    # Mock 输出
    # =========================================================================

    def _mock_output(self) -> UnifiedContext:
        """Mock 输出（两条板块情报，v5 policy 版本）。"""
        regime = MarketRegime(
            regime="transition",
            risk_budget=0.5,
            adx_value=22.0,
            cross_index_consistency=0.6,
            market_direction="分化",
            mainline_count=3,
            institutional_score=0.2,
            news_impact_score=0.1,
            fear_greed=0.55,
            sentiment_stage="neutral",
            sentiment_momentum=0.05,
            macro_overlay="Mock regime: transition",
        )

        mock_sectors = [
            SectorIntel(
                sector_name="半导体",
                sector_code="880422",
                sector_type="concept",
                tech_score=85.0,
                tech_detail="lifecycle=launch, day4, tier=S",
                capital_check="aligned",
                capital_detail="净流入425亿",
                news_check="catalyzed",
                news_detail="韩日存储芯片暴跌",
                sentiment_check="high",
                sentiment_detail="3只关联股票上热榜",
                composite_score=88.0,
                confidence=0.85,
                classification="actionable",
                reasoning="半导体: actionable, 4维共振",
                policy_version=POLICY_VERSION_V5_DEFENSIVE,
            ),
            SectorIntel(
                sector_name="AIGC",
                sector_code="880555",
                sector_type="concept",
                tech_score=72.0,
                tech_detail="lifecycle=acceleration, day4",
                capital_check="neutral",
                capital_detail="不在 top",
                news_check="catalyzed",
                news_detail="多模态AI突破",
                sentiment_check="medium",
                sentiment_detail="1只关联股票上热榜",
                composite_score=75.0,
                confidence=0.65,
                classification="caution",
                reasoning="AIGC: caution, 技术面强但资金未确认",
                policy_version=POLICY_VERSION_V5_DEFENSIVE,
            ),
        ]

        return UnifiedContext(
            status="normal",
            unified_signal="cautious",
            overall_confidence=0.65,
            final_position_limit=0.45,
            contradictions=[],
            common_root_cause=None,
            news_override=None,
            temporal_inconsistencies=[],
            key_risks=["市场分化，注意仓位控制"],
            key_opportunities=["确认板块: 半导体（score=88）"],
            concept_suggestions=[],
            reasoning="[Mock v5] regime=transition, 2个板块情报",
            data_quality=DataQuality(
                available_fields=["market", "sector", "capital", "news", "sentiment"],
            ),
            market_regime=regime,
            llm_refinement_used=False,
            ema_baseline=None,
            confirmed_sectors=mock_sectors,
            node6_policy_version=POLICY_VERSION_V5_DEFENSIVE,
            glue_consumed=False,
            glue_status="a6_retired",
        )
