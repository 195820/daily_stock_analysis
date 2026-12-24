# -*- coding: utf-8 -*-
"""
GOT 每日历史档存档

将每次 GOT Phase 1 运行的 6 个 Context + LLM reasoning 文本 + 运行元数据
存档到 data/got_daily/YYYYMMDD/ 目录。

设计目标：
- 支撑阈值回测、prompt 调优、信号复盘
- 永久保留（磁盘占用小，单档 ~50KB）
- JSON 人读友好（indent=2, ensure_ascii=False）
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Mapping, Optional

from src.got.schemas import (
    CapitalContext,
    MarketContext,
    NewsContext,
    SectorContext,
    SentimentContext,
    UnifiedContext,
)
from src.got.persistence import list_archive_dirs, load_regime_raw_segment_days  # noqa: F401

logger = logging.getLogger(__name__)


def _sanitize_nan(obj):
    """递归将 float nan/inf 替换为 None（allow_nan=False 落盘前清洗）"""
    import math
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _sanitize_nan(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_nan(v) for v in obj]
    if isinstance(obj, set):
        # 自定义 serializer 可能绕过 Pydantic 的 set→list 转换，防 NaN 漏网
        return [_sanitize_nan(v) for v in obj]
    return obj

# 节点键 → 存档文件名
CONTEXT_FILES = {
    "market": "market.json",
    "sector": "sector.json",
    "capital": "capital.json",
    "news": "news.json",
    "sentiment": "sentiment.json",
    "unified": "unified.json",
}

# reasoning.md 的节点标题
REASONING_NODE_TITLES = {
    "market": "Node 1 大盘分析",
    "sector": "Node 2 板块分析",
    "capital": "Node 3 资金面",
    "news": "Node 4 消息面",
    "sentiment": "Node 5 情绪面",
    "unified": "Node 6 聚合研判",
}

# 节点遍历顺序
NODE_ORDER = ("market", "sector", "capital", "news", "sentiment", "unified")

# A-P0-1: 归档目录遍历的唯一权威实现位于 persistence（7 个 loader 共用），
# 此处仅重导出供既有的 `from src.got.archive import list_archive_dirs` 调用方使用。


def archive_daily_run(
    *,
    market_ctx: MarketContext,
    sector_ctx: SectorContext,
    capital_ctx: CapitalContext,
    news_ctx: NewsContext,
    sentiment_ctx: SentimentContext,
    unified_ctx: UnifiedContext,
    run_date: Optional[date] = None,
    base_dir: Optional[Path] = None,
    use_mock: bool = False,
    start_time: Optional[datetime] = None,
) -> Path:
    """将一次 GOT 运行结果存档为当日历史档。

    Args:
        market_ctx: Node 1 输出
        sector_ctx: Node 2 输出
        capital_ctx: Node 3 输出
        news_ctx: Node 4 输出
        sentiment_ctx: Node 5 输出
        unified_ctx: Node 6 输出
        run_date: 运行日期，默认今天
        base_dir: 存档根目录，默认 data/got_daily
        use_mock: 是否 mock 运行（记录到 meta.json）
        start_time: 运行开始时间（用于计算耗时）

    Returns:
        存档目录路径
    """
    run_date = run_date or date.today()
    base_dir = base_dir or _default_base_dir()
    archive_dir = base_dir / run_date.strftime("%Y%m%d")
    tmp_dir = archive_dir.with_suffix(".tmp")
    old_dir = archive_dir.with_suffix(".old")

    # ① 写入旁路目录 .tmp（避免「整个写入期」窗口被并发读到半成品）
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # ② 替换前搬运：目标目录的 agent_glue.json 和 _replay/ 搬进 tmp
    # agent_glue.json 是当日影子结论，按 D-1「末版为准」必须随本轮覆盖；
    # 但 aggregator._save_glue_result 在归档前已直接写目标目录，故需搬运。
    # _replay/ 是回放模式的旁路产物，保留语义不变。
    if archive_dir.exists():
        glue_src = archive_dir / "agent_glue.json"
        if glue_src.exists():
            glue_dst = tmp_dir / "agent_glue.json"
            shutil.move(str(glue_src), str(glue_dst))
        # #14 ④ 影子旁路：aggregator._compute_regime_jump_shadow 在归档前写当日目录，
        # 同 glue 语义（当日影子结论末版为准），必须随本轮搬运否则被原子替换删除。
        jump_src = archive_dir / SHADOW_REGIME_JUMP_ARTIFACT
        if jump_src.exists():
            shutil.move(str(jump_src), str(tmp_dir / SHADOW_REGIME_JUMP_ARTIFACT))
        # Q1/埋伏宽限影子旁路（2026-10-16）：news_analysis._rescue_low_events 与
        # aggregator._compute_ambush_exit_grace_shadow 在归档前直写当日目录，同 glue
        # 语义（当日影子结论末版为准），必须随本轮搬运否则被原子替换删除。
        # 名单统一登记在模块级 PRE_ARCHIVE_ARTIFACTS，新增旁挂产物只改那一处。
        for _shadow_name in PRE_ARCHIVE_ARTIFACTS:
            _shadow_src = archive_dir / _shadow_name
            if _shadow_src.exists():
                shutil.move(str(_shadow_src), str(tmp_dir / _shadow_name))
        # Q1 audit: 搬运 degraded 取证文件（forensics 例外，不受 Q6-A 按日去重约束）
        # 文件名含 HHMMSS 字典序即时间序；同日多次失败仅保留最新 5 份，防止无限堆积
        _degraded_files = sorted(archive_dir.glob("agent_glue_degraded_*.json"), reverse=True)
        for degraded_file in _degraded_files[:5]:
            degraded_dst = tmp_dir / degraded_file.name
            shutil.move(str(degraded_file), str(degraded_dst))
        for stale_degraded in _degraded_files[5:]:
            stale_degraded.unlink(missing_ok=True)
        replay_src = archive_dir / "_replay"
        if replay_src.exists():
            replay_dst = tmp_dir / "_replay"
            shutil.move(str(replay_src), str(replay_dst))
        # Phase 6-1 盘中闸门：intraday/ 是盘中实时旁挂产物（0926/1125/1445 三时点
        # verdicts + summary），GOT 主链路通常晚于尾盘时点归档，必须随本轮搬运，
        # 否则被原子替换删除（同 glue/regime-jump 影子产物语义：当日结论末版为准）。
        intraday_src = archive_dir / "intraday"
        if intraday_src.exists():
            shutil.move(str(intraday_src), str(tmp_dir / "intraday"))

    contexts = {
        "market": market_ctx,
        "sector": sector_ctx,
        "capital": capital_ctx,
        "news": news_ctx,
        "sentiment": sentiment_ctx,
        "unified": unified_ctx,
    }

    # ③ 写入 6 个 Context JSON 到 tmp 目录
    # 使用 mode="python" 避免 Pydantic v2 对 numpy 类型的序列化错误，再由 _sanitize_for_json 清洗
    for key, ctx in contexts.items():
        _write_json(
            tmp_dir / CONTEXT_FILES[key],
            ctx.model_dump(mode="python"),
        )

    # v5-defensive 供数快照单独落盘（SectorContext.defensive_supply 为 exclude 字段，
    # 不进 sector.json；缺失时零文件、v2 零侵入）。
    _defensive_supply = getattr(sector_ctx, "defensive_supply", None)
    if _defensive_supply:
        _write_json(tmp_dir / "defensive_supply.json", _defensive_supply)

    # ④ 写入 reasoning.md 到 tmp 目录
    _write_reasoning_md(tmp_dir / "reasoning.md", contexts, run_date)

    # ⑤ 写入 meta.json 到 tmp 目录
    meta = _build_meta(
        run_date=run_date,
        use_mock=use_mock,
        start_time=start_time,
        contexts=contexts,
        archive_dir=archive_dir,
    )
    _write_json(tmp_dir / "meta.json", meta)

    # ⑥ 原子替换：目标→.old → .tmp→目标 → 删.old
    # 窗口从「整个写入期」缩短到「两次 rename 之间」。
    # Windows 兼容性：os.replace 对非空目录会失败，改用 os.rename 两步替换。
    # 崩溃恢复：若上次在两次 rename 之间中断，日期目录缺席而 .old 幸存 —— .old 被
    # persistence._SKIP_DIR_SUFFIXES 排除在 loader 之外，不恢复就会让该日归档彻底不可见。
    if not archive_dir.exists() and old_dir.exists():
        logger.warning("[GOT Archive] 检测到中断残留，先恢复归档目录: %s", old_dir)
        os.rename(str(old_dir), str(archive_dir))
    if archive_dir.exists():
        if old_dir.exists():
            shutil.rmtree(old_dir)
        os.rename(str(archive_dir), str(old_dir))
    os.rename(str(tmp_dir), str(archive_dir))
    if old_dir.exists():
        shutil.rmtree(old_dir)

    logger.info("[GOT Archive] 历史档已保存（原子替换）: %s", archive_dir)
    return archive_dir


def _default_base_dir() -> Path:
    """默认存档根目录：项目根目录下的 data/got_daily。"""
    # 从本文件位置推算：<project>/src/got/archive.py → <project>/data/got_daily
    project_root = Path(__file__).resolve().parent.parent.parent
    return project_root / "data" / "got_daily"


def _write_json(path: Path, data: dict) -> None:
    """写 JSON 文件，人读友好格式。处理 numpy 类型转换。"""
    cleaned = _sanitize_for_json(data)
    content = json.dumps(cleaned, ensure_ascii=False, indent=2, default=str)
    path.write_text(content, encoding="utf-8")


def _sanitize_for_json(obj):
    """递归清洗数据中的 numpy 类型，转为 Python 原生类型。"""
    import numpy as np
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v) for v in obj]
    # 处理 numpy 布尔类型（np.bool_ 和 numpy.bool）
    if isinstance(obj, (bool, np.bool_)) or type(obj).__name__ in ('bool_', 'bool'):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (np.str_,)):
        return str(obj)
    return obj


def _write_reasoning_md(
    path: Path,
    contexts: dict,
    run_date: date,
) -> None:
    """写 reasoning.md，汇总所有节点的 LLM 推理文本。"""
    lines = [f"# GOT 运行推理汇总 - {run_date}", ""]

    # v3: 全局环境 + 板块情报摘要（放在最前面）
    unified_ctx = contexts.get("unified")
    if unified_ctx:
        regime = getattr(unified_ctx, "market_regime", None)
        if regime:
            lines.append("## 🌍 全局环境（Level 0）")
            lines.append("")
            lines.append(f"- **Regime:** {regime.regime}")
            # v2.1: Regime 状态机信息
            dwell_days = getattr(regime, "dwell_days", 1)
            transition_count = getattr(regime, "transition_count", 0)
            transition_pending = getattr(regime, "transition_pending", None)
            lines.append(f"- **持续天数:** {dwell_days}")
            lines.append(f"- **近20日切换次数:** {transition_count}")
            if transition_pending:
                lines.append(f"- **待确认信号:** {transition_pending}（首次出现，待次日确认）")
            if dwell_days < 2:
                lines.append(f"- ⚠️ **低置信度:** regime 刚切换（dwell={dwell_days}），矛盾检测标记低置信")
            _effective_limit = getattr(unified_ctx, "final_position_limit", None)
            _risk_line = f"- **体制风险预算:** {regime.risk_budget:.0%}"
            if _effective_limit is not None:
                _risk_line += f"（有效仓位上限: {_effective_limit:.0%}）"
            lines.append(_risk_line)
            lines.append(f"- **恐贪指数:** {regime.fear_greed:.2f}（{regime.sentiment_stage}）")
            lines.append(f"- **板块方向:** {regime.market_direction}（{regime.mainline_count} 条主线）")
            lines.append(f"- **宏观摘要:** {regime.macro_overlay}")
            lines.append("")

        node6_meta = (
            unified_ctx.get("node6_v5_meta")
            if isinstance(unified_ctx, Mapping)
            else getattr(unified_ctx, "node6_v5_meta", None)
        )
        verify_meta = (
            node6_meta.get("verify")
            if isinstance(node6_meta, Mapping)
            else getattr(node6_meta, "verify", None)
        )
        verify_status = (
            verify_meta.get("status")
            if isinstance(verify_meta, Mapping)
            else getattr(verify_meta, "status", None)
        )
        verify_failed = verify_status == "failed"
        default_verify_note = "LLM核验失败(Fail-Closed)" if verify_failed else "—"

        confirmed = getattr(unified_ctx, "confirmed_sectors", [])
        actionable_list = [s for s in confirmed if s.classification == "actionable"]
        caution_list = sorted(
            [s for s in confirmed if s.classification == "caution"],
            key=lambda x: x.composite_score, reverse=True,
        )[:5]
        if actionable_list or caution_list:
            lines.append(f"## 📊 板块情报（Level 1）— 确认 {len(actionable_list)} 个 + 谨慎 {len([s for s in confirmed if s.classification == 'caution'])} 个")
            lines.append("")
            lines.append("| 状态 | 角色 | 板块 | 评分 | 资金 | 催化 | 热度 | 置信度 | 说明 |")
            lines.append("|------|------|------|------|------|------|------|--------|------|")
            for s in actionable_list[:10]:
                capital_emoji = {"aligned": "✅", "neutral": "⚪", "divergent": "❌"}.get(s.capital_check, "⚪")
                news_emoji = {"catalyzed": "✅", "neutral": "⚪", "negative": "❌"}.get(s.news_check, "⚪")
                sentiment_emoji = {"high": "🔥", "medium": "⚪", "low": "❄️"}.get(s.sentiment_check, "⚪")
                role = getattr(s, "sector_role", "mainline")
                if role == "mainline":
                    tier = getattr(s, "mainline_tier", None) or "?"
                    role_tag = f"🎯主线-{tier}"
                elif role == "ambush":
                    role_tag = "🔍埋伏"
                elif role == "cooling":
                    role_tag = "🔻高位降温"
                else:
                    role_tag = "📌独立"
                lines.append(
                    f"| ✅确认 | {role_tag} | {s.sector_name} | {s.composite_score:.0f} "
                    f"| {capital_emoji}{s.capital_check} "
                    f"| {news_emoji}{s.news_check} "
                    f"| {sentiment_emoji}{s.sentiment_check} "
                    f"| {s.confidence:.0%} "
                    f"| {getattr(s, 'verify_label', None) or default_verify_note} |"
                )
            for s in caution_list:
                capital_emoji = {"aligned": "✅", "neutral": "⚪", "divergent": "❌"}.get(s.capital_check, "⚪")
                news_emoji = {"catalyzed": "✅", "neutral": "⚪", "negative": "❌"}.get(s.news_check, "⚪")
                sentiment_emoji = {"high": "🔥", "medium": "⚪", "low": "❄️"}.get(s.sentiment_check, "⚪")
                status_icon = "⚠️谨慎"
                role = getattr(s, "sector_role", "mainline")
                role_tag = (
                    "主线" if role == "mainline"
                    else "埋伏" if role == "ambush"
                    else "降温" if role == "cooling"
                    else "独立"
                )
                lines.append(
                    f"| {status_icon} | {role_tag} | {s.sector_name} | {s.composite_score:.0f} "
                    f"| {capital_emoji}{s.capital_check} "
                    f"| {news_emoji}{s.news_check} "
                    f"| {sentiment_emoji}{s.sentiment_check} "
                    f"| {s.confidence:.0%} "
                    f"| {getattr(s, 'verify_label', None) or default_verify_note} |"
                )
            lines.append("")

    # Node 2 v2: 过热检测明细（v2: 9 维度；v2 契约无桶，直接扫特征行）
    sector_ctx = contexts.get("sector")
    if sector_ctx:
        overheat_sectors = []
        for m in (getattr(sector_ctx, "features", None) or []):
            sev = getattr(m, "overheat_severity", 0) or 0
            if sev > 0.3:
                lc = getattr(m, "lifecycle", None)
                overheat_sectors.append((
                    m.name, sev, int(getattr(lc, "days_since_launch", 0) or 0) if lc else 0,
                ))

        if overheat_sectors:
            overheat_sectors.sort(key=lambda x: -x[1])
            lines.append("### ⚠️ 过热警示板块")
            lines.append("")
            for name, sev, days in overheat_sectors[:8]:
                level = "🔴 exhausted" if sev > 0.5 else "🟡 warning"
                lines.append(f"- {level} **{name}** severity={sev:.2f} (相位D{days})")
            lines.append("")

    # Node 2 v2: 数据质量摘要
    if sector_ctx:
        dq = getattr(sector_ctx, "data_quality", None)
        degradation = getattr(dq, "degradation_summary", None) if dq else None
        confidence = getattr(sector_ctx, "confidence_level", "high")
        if degradation and "正常" not in degradation:
            lines.append(f"> ⚠️ **数据质量**: {degradation}")
            lines.append(f"> 评分可信度: **{confidence}**")
            lines.append("")

        # Node 2 v3: RRG 四象限分布摘要
        _all_sectors: list = list(getattr(sector_ctx, "features", None) or [])
        _rrg_counts: dict[str, int] = {"leading": 0, "improving": 0, "weakening": 0, "lagging": 0}
        for s in _all_sectors:
            rrg = getattr(s, "rrg", None)
            if rrg and rrg.quadrant in _rrg_counts:
                _rrg_counts[rrg.quadrant] += 1
        if any(_rrg_counts.values()):
            lines.append(
                f"> 📐 **RRG 象限分布**: "
                f"Leading {_rrg_counts['leading']} · "
                f"Improving {_rrg_counts['improving']} · "
                f"Weakening {_rrg_counts['weakening']} · "
                f"Lagging {_rrg_counts['lagging']}"
            )
            lines.append("")

    # ── 催化剂日历摘要（P1） ──
    news_ctx = contexts.get("news")
    cal = getattr(news_ctx, "catalyst_calendar", None) if news_ctx else None
    if cal and cal.events:
        # 2026-10-21：用 run_date 而非 date.today()——重渲染历史归档时，今日/未来分界
        # 必须锚定该归档日，否则隔天重跑会把旧归档的「未来事件」错判成过去。
        today = run_date
        # 2026-10-23 修：不再按 0.7 二次截断。`CATALYST_CONFIDENCE_GATE` 的既定口径是
        # 「低于 0.7 只进日历展示、标参考、退出评分」，此前这里硬筛 0.7 + 10-22 起低置信
        # 事件重新入历（narrative conf 0.50~0.60），导致标题写着 N 个事件、正文一条不渲染。
        from src.got.catalyst_config import CATALYST_CONFIDENCE_GATE
        from collections import defaultdict

        render_events = list(cal.events)

        def _ref_tag(e) -> str:
            return " ·参考" if e.confidence < CATALYST_CONFIDENCE_GATE else ""

        three_star = [e for e in cal.events if e.impact_level == 3]
        arrow_map = {"positive": "📈", "negative": "📉", "binary": "⚖️", "drift": "🌀"}

        def _fmt_event(e, *, date_prefix: str = "") -> str:
            stars = "★" * e.impact_level
            arrow = arrow_map.get(e.direction, "•")
            tag = f" `{e.category_tag}`" if e.category_tag else ""
            prefix = f"{date_prefix} " if date_prefix else ""
            return (
                f"- {prefix}{arrow} {stars} **{e.sector}**: {e.title}{tag} "
                f"(置信{e.confidence:.0%}{_ref_tag(e)})"
            )

        lines.append(f"## 📅 催化剂日历（{len(cal.events)} 事件，{len(three_star)} 个 ★★★）— {cal.refresh_mode}")
        lines.append("")

        # ── 今日关键事件（2026-10-21：按日期而非来源分类） ──
        # 旧口径把 source==global_map / category_tag==drift 一律塞进「持续传导（历史事件
        # 延续至生效，非今日发生）」——与日期无关：10-20 新闻 → 10-21 次日反应的
        # SK 海力士事件 event_date=今天、就是今日催化，却被标成「历史事件传导」。
        # 日历已按 event_date >= today 过滤（_load_active_events），事件日=今天即今日事件。
        # 2026-12 施工包 2.4：取消 [:8] 硬截断，标题计数与明细条数保持一致。
        today_events = [e for e in render_events if e.event_date == today]
        if today_events:
            lines.append(f"**今日（{today}）{len(today_events)} 个事件:**")
            for e in sorted(today_events, key=lambda x: (-x.impact_level, -x.confidence)):
                lines.append(_fmt_event(e))
            lines.append("")

        # ── 未来 2 周按日期展示（列出每日全部事件）──
        # 2026-12 施工包 2.4：取消 [:7] 天截断与每日仅 Top1 展示，
        # 使「未来 N 个事件」标题计数 = 实际明细条数。
        future_events = [e for e in render_events if e.event_date > today]
        if future_events:
            by_date = defaultdict(list)
            for e in future_events:
                by_date[e.event_date].append(e)

            lines.append(
                f"**未来 {len(future_events)} 个事件（按日期，共 {len(by_date)} 天）:**"
            )
            for d in sorted(by_date.keys()):
                day_events = sorted(by_date[d], key=lambda x: (-x.impact_level, -x.confidence))
                for e in day_events:
                    lines.append(_fmt_event(e, date_prefix=str(d)))
            lines.append("")

        # ── 按板块聚合：哪些板块有 upcoming catalyst ──
        if future_events:
            sector_events = defaultdict(list)
            for e in future_events:
                sector_events[e.sector].append(e)
            # 按事件数排序，展示有最多催化剂的板块（2026-12 施工包 2.4：取消 [:8]）
            top_sectors = sorted(sector_events.items(), key=lambda x: -len(x[1]))
            if top_sectors:
                lines.append(f"**板块催化密度（未来 2 周，共 {len(top_sectors)} 个板块）:**")
                for sector, evts in top_sectors:
                    dates = sorted(set(e.event_date for e in evts))
                    max_impact = max(e.impact_level for e in evts)
                    stars = "★" * max_impact
                    tag = f" `{evts[0].category_tag}`" if evts[0].category_tag else ""
                    lines.append(
                        f"- {stars} **{sector}**{tag}: {len(evts)} 个事件"
                        f" ({dates[0]}~{dates[-1]})"
                    )
                lines.append("")

    # ── 情绪阶段状态机摘要（v2.1）──
    sentiment_ctx = contexts.get("sentiment")
    if sentiment_ctx:
        stage_state = getattr(sentiment_ctx, "stage_state", None)
        persistence = getattr(sentiment_ctx, "persistence_regime", None)
        if stage_state or persistence:
            lines.append("## 🧠 情绪阶段状态机")
            lines.append("")
            if stage_state:
                direction_emoji = {"warming": "🔥", "cooling": "❄️", "stable": "⚪"}.get(
                    stage_state.momentum_direction, "⚪"
                )
                lines.append(f"- **当前阶段:** {stage_state.current_stage}")
                lines.append(f"- **持续天数:** {stage_state.dwell_days}")
                lines.append(f"- **动量方向:** {direction_emoji} {stage_state.momentum_direction}")
                if stage_state.contrarian_alert:
                    lines.append("- ⚠️ **反向信号:** 触发（连续升温到极端 / 极端阶段超时）")
                # 近 5 日阶段序列
                recent = stage_state.stage_transitions[-5:]
                if recent:
                    lines.append(f"- **近5日阶段:** {' → '.join(recent)}")
            if persistence:
                persistence_label = {
                    "high": "高持续（trending，异象显著）",
                    "low": "低持续（mean-reverting，反转策略有效）",
                    "medium": "中等持续",
                }.get(persistence, persistence)
                lines.append(f"- **情绪持续性:** {persistence_label}")
            lines.append("")

    for key in NODE_ORDER:
        ctx = contexts[key]
        title = REASONING_NODE_TITLES[key]
        lines.append(f"## {title}")
        lines.append("")
        reasoning = getattr(ctx, "reasoning", None)
        if reasoning:
            lines.append(reasoning.strip())
        else:
            lines.append("*（本次运行未生成 reasoning 文本）*")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _read_meta_safe(meta_path: Path) -> dict:
    """读取 meta.json，损坏/缺失时返回空 dict（不阻断归档）。"""
    if not meta_path.exists():
        return {}
    try:
        text = meta_path.read_text(encoding="utf-8")
        # 消毒：早期归档可能含 NUL 字节
        text = text.replace("\x00", "")
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.warning("[archive] 读取 meta.json 失败（已重置）: %s", e)
        return {}


def _build_allocation_summary(allocation: list) -> list[dict]:
    """从 TradeAllocation 列表提取简表（≤10 条）。

    每条: {symbol, name, action, target_value, weight}
    ``target_value`` 使用交易行动名义金额（sell/reduce 为卖出股数×参考价，
    买入为 target_value）；weight 为各自占 buy/sell 行动金额总和的比例；
    无分配或总和为零时 weight 为 0.0。
    """
    if not allocation:
        return []
    from src.got.decision_plan import allocation_notional

    items = []
    for a in allocation[:10]:
        items.append({
            "symbol": getattr(a, "symbol", ""),
            "name": getattr(a, "name", ""),
            "action": getattr(a, "action", ""),
            "target_value": allocation_notional(a),
        })
    total = sum(it["target_value"] for it in items) or 0.0
    for it in items:
        it["weight"] = round(it["target_value"] / total, 4) if total > 0 else 0.0
    return items


def _build_meta(
    *,
    run_date: date,
    use_mock: bool,
    start_time: Optional[datetime],
    contexts: dict,
    archive_dir: Optional[Path] = None,
) -> dict:
    """构建 meta.json 内容（Phase 1 侧）。

    §8 #1: 读取旧 meta.json 的 runs 数组，追加一条 phase1 条目后写回。
    旧 meta.json 的其它字段（funnel_stats 等）保留。
    """
    now = datetime.now()
    meta: dict = {
        "run_date": run_date.isoformat(),
        "run_timestamp": now.isoformat(timespec="seconds"),
        "use_mock": use_mock,
        "git_commit": _get_git_commit(),
        # A-P0-9: 快照标签（只落归档侧，不进节点 JSON / SQLite）
        "snapshot_time": now.isoformat(timespec="seconds"),
        "bar_complete": _is_bar_complete(run_date, now),
    }

    # F3（批次 F）：评分/阈值公式版本戳写入归档，供回测按版本分组（防多版本混池统计）。
    try:
        from src.got.catalyst_config import SCORING_FORMULA_VERSION
        meta["scoring_formula_version"] = SCORING_FORMULA_VERSION
    except Exception:  # noqa: BLE001 - 版本戳缺失不阻断归档
        pass

    if start_time:
        meta["duration_seconds"] = round(
            (now - start_time).total_seconds(), 1
        )

    # 数据质量摘要
    data_quality_summary = {}
    for key, ctx in contexts.items():
        dq = getattr(ctx, "data_quality", None)
        if dq is None:
            continue
        if getattr(dq, "fetch_failed_fields", None):
            data_quality_summary[key] = "degraded"
        elif getattr(dq, "missing_fields", None):
            data_quality_summary[key] = "partial"
        else:
            data_quality_summary[key] = "normal"
    if data_quality_summary:
        meta["data_quality_summary"] = data_quality_summary

    # CapitalContext 特有：缺失维度
    capital_ctx = contexts.get("capital")
    missing_dims = getattr(capital_ctx, "missing_dimensions", None)
    if missing_dims:
        meta["missing_dimensions"] = {"capital": list(missing_dims)}

    # LLM 模型（从常见环境变量推断）
    llm_model = (
        os.getenv("LITELLM_MODEL")
        or os.getenv("DEEPSEEK_MODEL")
        or os.getenv("OPENAI_MODEL")
    )
    if llm_model:
        meta["llm_model"] = llm_model

    # C-P10: 震荡惩罚可观测化（零行为变更，只记录本次运行是否生效）
    unified_ctx = contexts.get("unified")
    if unified_ctx is not None:
        market_regime = getattr(unified_ctx, "market_regime", None)
        if market_regime is not None:
            transition_count = getattr(market_regime, "transition_count", 0) or 0
            meta["regime_choppiness_penalty_applied"] = transition_count >= 5
            meta["transition_count_raw_segment_days"] = load_regime_raw_segment_days(20)

    # §8 #1: 运行记次——读取旧 meta.json，merge 现有字段 + runs 数组追加 phase1 条目
    if archive_dir is not None:
        old_meta = _read_meta_safe(archive_dir / "meta.json")
        # 保留旧 meta 中的非覆盖字段（如 funnel_stats、net_preflight 等）
        for k, v in old_meta.items():
            if k not in meta:
                meta[k] = v
        # runs 数组：追加 phase1 条目
        existing_runs = old_meta.get("runs", [])
        if not isinstance(existing_runs, list):
            existing_runs = []
        new_seq = len(existing_runs) + 1
        existing_runs.append({
            "run_seq": new_seq,
            "run_at": now.isoformat(timespec="seconds"),
            "phase": "phase1",
            "allocation_summary": [],
            "position_ratio": None,
        })
        meta["runs"] = existing_runs

    return meta


def _get_git_commit() -> str:
    """获取当前 git commit short hash（失败时返回 'unknown'）。"""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _is_bar_complete(run_date: date, now: datetime) -> bool:
    """判断当日日线是否已走完（15:00 后且为交易日）。

    A-P0-9: 标记收盘后补跑版（如 0910 17:51），便于 P6 兑现追踪按 bar_complete 分组。
    先用墙钟判断（简单、与 13:30 节奏配合），后续如需精确再改为 bar 时间戳。
    """
    # 时间条件：15:00 后
    if now.time() < time(15, 0):
        return False
    # 交易日条件：尝试用交易日历判断
    try:
        from src.core.trading_calendar import is_market_open
        return is_market_open("cn", run_date)
    except Exception as exc:
        # 交易日历不可用时降级为工作日判断 —— 该降级会影响 bar_complete 语义
        # （法定节假日被误判为交易日），故用 warning 而非 debug，确保生产可见
        logger.warning("[archive] 交易日历判断失败，降级为工作日: %s", exc)
        return run_date.weekday() < 5


SHADOW_SECTION_TITLE = "## 🧪 影子模式观测"

# 影子段只展示当前生效的观测/影子线；已退役历史线不再渲染。
SHADOW_READING_BASELINE_NOTE = (
    "> 当前仅展示生效中的观测/影子线（主题观察账本 trace、持仓供给、Node 7 复核影子）；"
    "旧版已退役影子线不再产出或披露。"
)

# 影子产物文件名（与 A5 既有的 agent_glue.json 对称，均落在 data/got_daily/{date}/）
GLUE_ARTIFACT = "agent_glue.json"
SHADOW_T1_ARTIFACT = "shadow_t1.json"
SHADOW_T1H_ARTIFACT = "shadow_t1h.json"
SHADOW_REGIME_JUMP_ARTIFACT = "shadow_regime_jump.json"
# v5-defensive（2026-12-09 转正）：aggregator 在归档前直写当日目录，必须随原子替换搬运。
NODE6_V5_ARTIFACT = "node6_v5_defensive.json"
DEFENSIVE_SUPPLY_ARTIFACT = "defensive_supply.json"
SHADOW_MEG_ARTIFACT = "shadow_meg.json"
SHADOW_FTS_ARTIFACT = "shadow_fts.json"
SHADOW_BEAR_GATE_ARTIFACT = "shadow_bear_gate.json"
SHADOW_LOW_EVENTS_ARTIFACT = "shadow_low_events.json"
SHADOW_AMBUSH_EXIT_GRACE_ARTIFACT = "shadow_ambush_exit_grace.json"
# Node 4 分层粗筛 trace（2026-10-29）：news_retrieval.read_news 在归档前直写当日目录，
# 不搬进 tmp 会被 archive_daily_run 的原子替换删除（与 glue/low-events 同语义）。
NEWS_RETRIEVAL_TRACE_ARTIFACT = "news_retrieval_trace.json"
SHADOW_ATTENTION_ARTIFACT = "shadow_attention.json"
SHADOW_SHORTLIST_QUOTA_ARTIFACT = "shadow_shortlist_quota.json"
# Phase 1：Node 4 AI 归属 trace/响应归档（orchestrator 在归档前直写当日目录）。
BOARD_NEWS_ATTRIBUTION_ARTIFACT = "board_news_attribution.json"
# Node 4 v2.0：事实源管线 trace（pipeline 在归档前直写当日目录）。
NODE4_V2_TRACE_ARTIFACT = "node4_v2_trace.json"
# Node 4 v3.0：三轨 + 一锚流水线 trace（pipeline 在归档前直写当日目录）。
NODE4_V3_TRACE_ARTIFACT = "node4_v3_trace.json"
# Node 4 v3.0 影子期双跑对比产物（v2 主决策，v3 只读观测）。
NODE4_V3_DUAL_SHADOW_ARTIFACT = "node4_v3_dual_shadow.json"

# 归档前直写当日目录、必须随原子替换搬运进 tmp 的产物（单一登记点）。
# 新增此类旁挂文件时同时登记于此，否则同日后跑一次就会被删除（2026-10-30 实锤：
# Node 4 已 4 次落盘 shadow_attention，仍因白名单漏登而在归档后消失）。
THEME_LEDGER_ARTIFACT = "theme_ledger.json"

PRE_ARCHIVE_ARTIFACTS = (
    THEME_LEDGER_ARTIFACT,
    NODE6_V5_ARTIFACT,
    DEFENSIVE_SUPPLY_ARTIFACT,
    SHADOW_LOW_EVENTS_ARTIFACT,
    SHADOW_AMBUSH_EXIT_GRACE_ARTIFACT,
    NEWS_RETRIEVAL_TRACE_ARTIFACT,
    BOARD_NEWS_ATTRIBUTION_ARTIFACT,
    NODE4_V2_TRACE_ARTIFACT,
    NODE4_V3_TRACE_ARTIFACT,
    NODE4_V3_DUAL_SHADOW_ARTIFACT,
    SHADOW_ATTENTION_ARTIFACT,
    SHADOW_SHORTLIST_QUOTA_ARTIFACT,
    "agent_run.json",
    "agent_steps.jsonl",
    "narrative_context.json",
    "run_card.json",
)


def _shadow_display_name(name: str, symbol: str) -> str:
    """影子段的股票显示名。

    部分持仓的 `name` 字段等于代码（backlog §2 P1-1，已知未修），
    此时只显示代码一次，避免出现「600250（600250）」。
    """
    text = (name or "").strip()
    return f"{text}（{symbol}）" if text and text != symbol else (symbol or text)


def _board_column_label(column: Mapping) -> str:
    """主驱动板展示标签：name(code/status)，缺失时显式占位。"""
    code = str(column.get("primary_board_code") or "").strip()
    name = str(column.get("primary_board_name") or "").strip()
    status = str(column.get("primary_board_status") or "").strip()
    if code:
        if name and status:
            return f"{name}({code}/{status})"
        if name:
            return f"{name}({code})"
        return f"{code}/{status}" if status else code
    return status or "—"


def _board_three_column_text(column: Mapping) -> str:
    """主驱动板三栏单行：主驱动板 ｜ L2 ｜ L3；缺失字段显示占位。"""
    label = _board_column_label(column)
    l2 = str(column.get("l2_text") or "").strip() or "—"
    l3 = str(column.get("l3_text") or "").strip() or "—"
    return f"主驱动板: {label} ｜ L2: {l2} ｜ L3: {l3}"


def _render_shadow_theme_watch(unified: "dict | None", run_date: "date | None" = None) -> list[str]:
    """主题观察提醒（P2-b trace）：只展示段内板块与输出桶可见性，不参与任何判定。

    与其它影子线不同，本线**不进** SHADOW_PROGRESS_RULES：trace 不设转正时钟；
    开关关闭或无快照时返回空列表（不占版面、不产出「无产物」噪声）。
    """
    shadow = (unified or {}).get("theme_watch_shadow")
    if not shadow:
        return []
    entries = shadow.get("entries") or []
    as_of = str(shadow.get("as_of") or "")
    stale_note = ""
    if run_date is not None and as_of and as_of != run_date.isoformat():
        stale_note = "（当日快照缺失，展示 T-1 或更早）"
    lines = [
        f"**主题观察提醒**（trace，不参与评分/候选/仓位）：as_of `{as_of}`{stale_note}，"
        f"观察 {shadow.get('observation_count', 0)} 条，展示 {shadow.get('watch_count', 0)} 条，"
        f"容量截断 {shadow.get('dropped_count', 0)} 条（`theme_ledger.json`）。"
    ]
    for item in entries[:8]:
        buckets = [
            label for flag, label in (
                ("in_active_output", "active"),
                ("in_ambush_output", "ambush"),
                ("in_near_miss_output", "near-miss"),
                ("in_top_output", "top"),
            ) if item.get(flag)
        ]
        lines.append(
            f"- `{item.get('board_name', '?')}({item.get('board_code', '?')})` "
            f"age={item.get('age_days')} strength={item.get('strength')} "
            f"段状态={item.get('status')} 输出桶={','.join(buckets) or '无'}"
        )
    lines.append("")
    return lines


def _render_shadow_holdings_llm_review(shadow: "dict | None") -> list[str]:
    """Node 7 v2.0 局部 LLM 持仓复核影子（只留痕，不改 allocation）。"""
    if not shadow or not shadow.get("enabled"):
        return []
    items = shadow.get("items") or []
    lines = [
        f"**持仓 LLM 复核影子**（只留痕不改决策）：复核 "
        f"{shadow.get('reviewed', len(items))} 只"
        + (f"，{shadow.get('skipped_reason')}" if shadow.get("skipped_reason") else "")
        + "。"
    ]
    for item in items:
        symbol = item.get("symbol", "?")
        name = _shadow_display_name(item.get("name", ""), symbol)
        error = item.get("error")
        columns = _board_three_column_text(item) if isinstance(item, Mapping) else "—"
        if error:
            lines.append(f"- **{name}**：错误 `{error}`；{columns}")
        else:
            lines.append(
                f"- **{name}**：确定性 `{item.get('deterministic_action')}` → "
                f"影子 `{item.get('shadow_action')}`"
                f"（{item.get('shadow_reason') or '—'}）；{columns}"
            )
    lines.append("")
    return lines


def _render_shadow_section(
    *,
    unified: "dict | None" = None,
    holdings_supply: "dict | None" = None,
    holdings_llm_review_shadow: "dict | None" = None,
    run_date: "date | None" = None,
) -> list[str]:
    """渲染「影子模式观测」段（reasoning.md 末尾，仅当前生效观测线）。"""
    lines = [SHADOW_SECTION_TITLE, "", SHADOW_READING_BASELINE_NOTE, ""]
    lines += _render_shadow_theme_watch(unified, run_date=run_date)
    lines += _render_shadow_holdings_supply(holdings_supply)
    lines += _render_shadow_holdings_llm_review(holdings_llm_review_shadow)
    return lines


def _render_shadow_holdings_supply(supply: "dict | None") -> list[str]:
    """H1 持仓数据供给（原则②）：Node 2/3/6 是否为持仓产出了分析数据。

    非影子线、不改决策——纯粹回答「前序节点到底给持仓喂了没有」，
    避免再出现「持仓板块跌出名单 → lifecycle 缺失 → 40/60 降温档误判」时无从归因。
    无产物（无持仓诉求/未跑）→ []（reasoning.md 逐字节不变）。
    """
    if not supply:
        return []
    coverage = supply.get("coverage") or {}
    flow = supply.get("flow") or {}
    flow_alerts = supply.get("flow_alerts") or []
    intel = supply.get("intel") or []

    lines = ["**持仓数据供给（H1，供数不改选股）**"]
    if coverage:
        lines.append(
            f"- Node 2 板块诉求 {len(coverage.get('wishes') or [])}："
            f"已覆盖 {len(coverage.get('covered') or [])} / "
            f"补拉 {len(coverage.get('tracked') or [])} / "
            f"缺失 {len(coverage.get('missing') or [])}"
            f"（status=`{coverage.get('status', '')}`）"
            + (f"，{coverage.get('note')}" if coverage.get("note") else "")
        )
        if coverage.get("missing"):
            lines.append(f"  - 未取到: {'、'.join(coverage.get('missing') or [])}")
    if isinstance(flow, dict) and (flow.get("wishes") or flow.get("index")):
        lines.append(
            f"- Node 3 资金流索引：命中 {flow.get('hit_count', 0)}/"
            f"{len(flow.get('wishes') or [])} 个持仓板块"
            + (f"；{flow.get('note')}" if flow.get("note") else "")
        )
    else:
        lines.append("- Node 3 资金流索引：无持仓诉求 / open thesis 缺失")
    if flow_alerts:
        names: list[str] = []
        for alert in flow_alerts:
            if not isinstance(alert, dict):
                continue
            label = str(
                alert.get("board_name")
                or alert.get("name")
                or alert.get("symbol")
                or ""
            ).strip()
            if label and label not in names:
                names.append(label)
        line = f"- Node 3 持仓资金告警 {len(flow_alerts)} 条"
        if names:
            shown = names[:8]
            line += f"：{'、'.join(shown)}"
            if len(names) > len(shown):
                line += f"（展示 8/{len(names)}）"
        lines.append(line)
    if intel:
        def _intel_label(item: dict) -> str:
            card = str(item.get("capital_card") or "").strip()
            phase = str(item.get("capital_phase") or "").strip()
            if card:
                return card
            if phase:
                return f"阶段:{phase}"
            return (
                f"{item.get('lifecycle') or '无phase'}"
                + (f"/day{item.get('day')}" if item.get("day") else "")
                + f"/{item.get('strength')}分)"
            )

        rows = "、".join(
            f"{i.get('name')}({_intel_label(i)})" for i in intel[:8]
        )
        suffix = f"（展示 8/{len(intel)}）" if len(intel) > 8 else ""
        lines.append(f"- Node 6 持仓专属情报 {len(intel)} 个：{rows}{suffix}")
    if len(lines) == 1:
        lines.append("- 本次无持仓板块诉求（无持仓或全部已由选股通道覆盖）")
    lines.append("")
    return lines


def _read_json_quiet(path: Path) -> "dict | None":
    """读 JSON；文件缺失或损坏时返回 None（影子段降级为「无产物」而非中断归档）。"""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("[Archive] 影子产物读取失败 %s: %s", path.name, exc)
        return None


def _append_phase2_reasoning(reasoning_path: Path, decision) -> None:
    """覆盖写 Phase 2 reasoning 到 reasoning.md。

    D-P6（A-P0-8 子任务）: Phase 2 同样遵守「末版为准」，同日重跑时
    先清理旧的「Node 7 交易建议」段再写新内容，而非追加（避免 reasoning.md 出现多份）。
    """
    # 读取现有内容，截取 Node 7 段之前的部分
    existing_content = ""
    if reasoning_path.exists():
        full_text = reasoning_path.read_text(encoding="utf-8")
        # 找到 "## Node 7 交易建议" 段的位置
        marker = "## Node 7 交易建议"
        idx = full_text.find(marker)
        if idx >= 0:
            # 截取 Node 7 段之前的内容
            existing_content = full_text[:idx].rstrip()
        else:
            existing_content = full_text.rstrip()

    # 构建新的 Phase 2 内容
    lines = []
    if existing_content:
        lines.append(existing_content)
        lines.append("")
    lines.append(f"## Node 7 交易建议")
    lines.append("")
    lines.append(decision.reasoning)
    lines.append("")
    if decision.allocation:
        lines.append(f"**操作总结:** {decision.summary}")
        lines.append("")
        lines.append("**交易明细:**")
        lines.append("")
        from src.got.decision_plan import allocation_notional

        for alloc in decision.allocation:
            lines.append(
                f"- **{alloc.action.upper()}** {alloc.name} "
                f"({alloc.symbol}): {alloc.quantity_delta:+d} 股, "
                f"¥{allocation_notional(alloc):,.0f}"
            )
            lines.append(f"  - 理由: {alloc.reasoning}")
            lines.append(f"  - 止损: ¥{alloc.stop_loss:.2f}, "
                         f"风险收益比: {alloc.risk_reward_ratio:.2f}")
        lines.append("")
    _frozen_watchlist = getattr(decision, "frozen_buy_watchlist", None) or []
    if _frozen_watchlist:
        lines.append(f"### 研究选股观察池（买入冻结，仅回测/观察 — {len(_frozen_watchlist)} 只）")
        lines.append("")
        for idx, item in enumerate(_frozen_watchlist, start=1):
            if not isinstance(item, Mapping):
                continue
            sym = str(item.get("symbol", "") or "")
            nm = str(item.get("name", "") or sym)
            bname = str(item.get("board_name", "") or item.get("board_code", ""))
            bcode = str(item.get("board_code", "") or "")
            brank = item.get("board_rank")
            rank_tag = f"#{brank} " if brank else ""
            amt = float(item.get("avg_amt_20d") or 0.0) / 1e8
            ref_p = item.get("ref_price")
            stop_p = item.get("theoretical_stop_loss")
            price_part = f" | 参考价 ¥{ref_p:.2f}" if isinstance(ref_p, (int, float)) else ""
            stop_part = f" | 理论止损 ¥{stop_p:.2f}" if isinstance(stop_p, (int, float)) else ""
            lines.append(
                f"- {idx}. **{nm}（{sym}）** — {rank_tag}{bname}({bcode}) | "
                f"20日均额 {amt:.2f}亿{price_part}{stop_part}"
            )
        lines.append("")
    if decision.warnings:
        lines.append("**风险提示:**")
        lines.append("")
        for w in decision.warnings:
            lines.append(f"- {w}")
        lines.append("")
    # Node 7 持仓主驱动板三栏（新字段缺省为空，旧归档/最小决策壳零变化）
    _board_columns = getattr(decision, "holdings_board_columns", None) or []
    if _board_columns:
        lines.append("### 持仓主驱动板三栏")
        lines.append("")
        for item in _board_columns:
            if not isinstance(item, Mapping):
                continue
            symbol = str(item.get("symbol", "") or "").strip()
            name = _shadow_display_name(item.get("name", ""), symbol)
            lines.append(f"- **{name}**：{_board_three_column_text(item)}")
        lines.append("")
    # P4：埋伏退出信号
    ambush_exits = getattr(decision, "ambush_exit_signals", [])
    if ambush_exits:
        lines.append(f"**🔍 埋伏退出信号（{len(ambush_exits)} 条）:**")
        lines.append("")
        for exit_info in ambush_exits:
            lines.append(
                f"- {exit_info.get('symbol', '')} "
                f"({exit_info.get('sector', '')}/{exit_info.get('category_tag', '?')}): "
                f"`{exit_info.get('exit_signal', '')}`"
            )
        lines.append("")

    # 决策编排层（decision_plan.py 的 reconcile/assemble）输出透传（2026-10-20）：
    # 逐条列出昨日对账回填与当日计划装配，使 trade_plans 表内容在 reasoning.md 可复盘。
    # 空列表（缺省/未接线）不渲染任何行——off 态 reasoning.md 逐字节不变。
    _trade_plan_log = getattr(decision, "trade_plan_log", None)
    if _trade_plan_log:
        lines.append("### 决策编排层（trade_plans 装配/对账）")
        lines.append("")
        lines.extend(
            entry if entry.startswith("- ") else f"- {entry}" for entry in _trade_plan_log
        )
        lines.append("")

    # 板块身份校验（web 证据）—— 2026-10-20：efinance 跨口径比对退役后，member 票的
    # 支持原文在此留痕，便于人工抽检"这条判定靠的是哪句话"。
    # 空列表（缺省/当日全被否）不渲染任何行：off 态 reasoning.md 逐字节不变。
    _sector_evidence = getattr(decision, "sector_verify_evidence", None)
    if _sector_evidence:
        lines.append("### 板块身份校验（web 证据）")
        lines.append("")
        for item in _sector_evidence:
            lines.append(
                f"- [{item.get('sector', '')}] {item.get('symbol', '')}: "
                f"「{item.get('quote', '')}」"
                f"（{item.get('provider', '')} / {item.get('query', '')}）"
            )
        lines.append("")

    # 影子模式观测（当前生效观测线）——挂在 Node 7 之后，同日重跑时随 Node 7 段一并被丢弃重建
    day_dir = reasoning_path.parent
    _unified_json = _read_json_quiet(day_dir / "unified.json") or {}
    _pd_json = _read_json_quiet(day_dir / "portfolio_decision.json") or {}
    try:
        _shadow_run_date = datetime.strptime(day_dir.name, "%Y%m%d").date()
    except ValueError:
        _shadow_run_date = None
    # H1 持仓数据供给留痕（2026-10-27）：Node 2 覆盖率 / Node 3 资金索引 / Node 6 专属情报
    _holdings_supply = None
    try:
        _sec_json = _read_json_quiet(day_dir / "sector.json") or {}
        _cap_json = _read_json_quiet(day_dir / "capital.json") or {}
        _h_intel_raw = _unified_json.get("holdings_intel") or []
        _h_flow = ((_cap_json.get("evidence") or {}).get("holdings_flow_index"))
        _h_alerts = _cap_json.get("holdings_capital_alerts") or []
        _h_cov = _sec_json.get("holdings_coverage")
        if _h_intel_raw or _h_flow or _h_cov or _h_alerts:
            _holdings_supply = {
                "coverage": _h_cov,
                "flow": _h_flow,
                "flow_alerts": _h_alerts,
                "intel": [
                    {
                        "name": i.get("sector_name"),
                        "capital_phase": i.get("capital_phase"),
                        "capital_card": (
                            i.get("capital_semantic_card")
                            or i.get("capital_game_card")
                            or i.get("capital_detail")
                        ),
                        "lifecycle": (i.get("lifecycle") or {}).get("phase"),
                        "day": (i.get("lifecycle") or {}).get("days_since_launch"),
                        "strength": i.get("tech_score"),
                    }
                    for i in _h_intel_raw
                ],
            }
    except Exception:  # noqa: BLE001 — 留痕组装失败不得中断归档
        _holdings_supply = None
    lines += _render_shadow_section(
        unified=_unified_json,
        holdings_supply=_holdings_supply,
        holdings_llm_review_shadow=_pd_json.get("holdings_llm_review_shadow"),
        run_date=_shadow_run_date,
    )

    reasoning_path.write_text("\n".join(lines), encoding="utf-8")


# ── Phase 2: 统一决策节点存档 ──


def archive_phase2(
    decision: "PortfolioDecision",
    run_date: date,
) -> None:
    """
    存档 Phase 2 决策到 data/got_daily/YYYYMMDD/portfolio_decision.json
    并追加 Phase 2 reasoning 到 reasoning.md

    Args:
        decision: Phase 2 统一决策节点输出
        run_date: 运行日期
    """
    from src.got.schemas import PortfolioDecision

    base_dir = _default_base_dir()
    date_str = run_date.strftime("%Y%m%d")
    output_dir = base_dir / date_str
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. 写入 portfolio_decision.json（全量 model_dump，原子写 + 回读自检）
    output_path = output_dir / "portfolio_decision.json"
    payload = decision.model_dump(mode="json")
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    except ValueError:
        logger.warning("[archive] 决策数据含 NaN/Inf 字段，已清洗为 null 后落盘")
        text = json.dumps(_sanitize_nan(payload), ensure_ascii=False, indent=2, allow_nan=False)
    tmp_path = output_path.with_suffix(".json.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    # 回读自检：先验 tmp 再原子替换，正式文件永不被半截 JSON 污染
    try:
        json.loads(tmp_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        corrupt_path = output_path.with_suffix(".json.corrupt")
        try:
            os.replace(tmp_path, corrupt_path)
        except OSError:
            pass
        logger.error(
            f"[archive] portfolio_decision.json 回读自检失败，"
            f"坏文件保留为 {corrupt_path.name}: {e}"
        )
        raise
    os.replace(tmp_path, output_path)

    # 1b. 合并 Phase 2 数据进 meta.json
    # - 项三 3a（外网对标 2026-10-11）：funnel_stats 候选池归零率基线
    # - §8 #1：enrichment（runs 数组最后一条 phase1 → full，附加 allocation_summary + position_ratio）
    # archive_daily_run 先于 Phase 2 写 meta.json（当时 Node 尚未选股），
    # 此处回读-改-写（原子），失败不阻断。
    meta_path = output_dir / "meta.json"
    try:
        meta = _read_meta_safe(meta_path)
        changed = False

        # funnel_stats（有则写）
        if getattr(decision, "funnel_stats", None):
            meta["funnel_stats"] = decision.funnel_stats
            changed = True

        # §8 #1: runs enrichment — 最后一条 run 从 phase1 升级为 full
        runs = meta.get("runs")
        if isinstance(runs, list) and runs:
            last = runs[-1]
            if isinstance(last, dict) and last.get("phase") == "phase1":
                last["phase"] = "full"
                last["allocation_summary"] = _build_allocation_summary(
                    getattr(decision, "allocation", [])
                )
                ra = getattr(decision, "risk_assessment", None)
                if ra is not None:
                    last["position_ratio"] = getattr(ra, "current_position_ratio", None)
                changed = True

        if changed:
            _meta_tmp = meta_path.with_name(f"meta.json.{os.getpid()}.tmp")
            _meta_tmp.write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(_meta_tmp, meta_path)
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("[archive] meta.json Phase 2 合并失败（已忽略）: %s", e)

    # 2. 生成独立的交易建议 MD 文档
    trading_md_path = output_dir / "trading_recommendations.md"
    with open(trading_md_path, "w", encoding="utf-8") as f:
        # Q4-D audit: 盘中快照警告（bar_complete=false 时）
        if any(a.intraday_snapshot for a in decision.allocation):
            f.write(f"## ⚠️ 盘中快照警告\n\n")
            f.write(f"**价格与止损基于盘中快照（bar_complete=false），非收盘价，仅供参考**\n\n")
        f.write(f"# Phase 2 交易建议 — {run_date}\n\n")
        f.write(f"## 风险评估\n\n")
        f.write(f"- **仓位上限:** {decision.risk_assessment.position_limit:.0%}\n")
        f.write(f"- **当前仓位:** {decision.risk_assessment.current_position_ratio:.0%}\n")
        f.write(f"- **止损线:** {decision.risk_assessment.stop_loss_threshold:.0%}\n")
        f.write(f"- **约束理由:** {decision.risk_assessment.constraint_reasoning}\n\n")

        f.write(f"## 持仓分析\n\n")
        holdings = [s for s in decision.unified_scoring if s.is_holding]
        _board_column_map = {
            str(item.get("symbol") or "").strip(): item
            for item in (getattr(decision, "holdings_board_columns", None) or [])
            if isinstance(item, Mapping)
        }
        if holdings:
            for i, score in enumerate(holdings, 1):
                f.write(f"### {i}. {score.name} ({score.symbol})\n\n")
                f.write(f"- **综合评分:** {score.composite_score:.1f}/100\n")
                f.write(f"- **动作建议:** {score.action_recommendation}\n")
                f.write(f"- **置信度:** {score.confidence:.0%}\n")
                _column = _board_column_map.get(str(score.symbol or "").strip()) or {}
                f.write(f"- **主驱动板:** {_board_column_label(_column)}\n")
                f.write(
                    f"- **L2:** {str(_column.get('l2_text') or '').strip() or '—'}\n"
                )
                f.write(
                    f"- **L3:** {str(_column.get('l3_text') or '').strip() or '—'}\n\n"
                )
                f.write(f"**评分明细:**\n")
                for dim, val in score.dimension_scores.items():
                    f.write(f"- {dim}: {val:.1f}\n")
                f.write(f"\n**理由:** {score.reasoning}\n\n")
        else:
            f.write(f"当前无持仓\n\n")

        # 标题按实际条数渲染：持仓行不进候选表，"Top 5" 是上限不是承诺
        candidates = [s for s in decision.unified_scoring if not s.is_holding][:5]
        f.write(f"## 候选股评分 Top {len(candidates)}\n\n")
        for i, score in enumerate(candidates, 1):
            f.write(f"### {i}. {score.name} ({score.symbol})\n\n")
            f.write(f"- **综合评分:** {score.composite_score:.1f}/100\n")
            f.write(f"- **动作建议:** {score.action_recommendation}\n")
            f.write(f"- **置信度:** {score.confidence:.0%}\n\n")
            f.write(f"**评分明细:**\n")
            for dim, val in score.dimension_scores.items():
                f.write(f"- {dim}: {val:.1f}\n")
            f.write(f"\n**理由:** {score.reasoning}\n\n")

        frozen_watchlist = getattr(decision, "frozen_buy_watchlist", None) or []
        if frozen_watchlist:
            f.write(
                f"## 研究选股观察池（买入冻结，仅回测/观察 — {len(frozen_watchlist)} 只）\n\n"
            )
            for idx, item in enumerate(frozen_watchlist, 1):
                if not isinstance(item, Mapping):
                    continue
                sym = str(item.get("symbol", "") or "")
                nm = str(item.get("name", "") or sym)
                bname = str(item.get("board_name", "") or item.get("board_code", ""))
                bcode = str(item.get("board_code", "") or "")
                brank = item.get("board_rank")
                rank_tag = f"#{brank} " if brank else ""
                amt = float(item.get("avg_amt_20d") or 0.0) / 1e8
                ref_p = item.get("ref_price")
                stop_p = item.get("theoretical_stop_loss")
                price_part = f" | 参考价 ¥{ref_p:.2f}" if isinstance(ref_p, (int, float)) else ""
                stop_part = f" | 理论止损 ¥{stop_p:.2f}" if isinstance(stop_p, (int, float)) else ""
                f.write(
                    f"- {idx}. **{nm} ({sym})** — {rank_tag}{bname}({bcode}) | "
                    f"20日均额 {amt:.2f}亿{price_part}{stop_part}\n"
                )
            f.write("\n")

        f.write(f"## 交易建议 ({len(decision.allocation)} 条)\n\n")
        if decision.allocation:
            f.write(f"**操作总结:** {decision.summary}\n\n")
            from src.got.decision_plan import allocation_notional

            for alloc in decision.allocation:
                action_emoji = {"buy": "🟢", "sell": "🔴", "hold": "🟡"}.get(alloc.action, "⚪")
                f.write(f"### {action_emoji} {alloc.action.upper()} {alloc.name} ({alloc.symbol})\n\n")
                f.write(f"- **数量:** {alloc.quantity_delta:+d} 股\n")
                f.write(f"- **金额:** ¥{allocation_notional(alloc):,.0f}\n")
                f.write(f"- **价格区间:** ¥{alloc.price_range[0]:.2f} ~ ¥{alloc.price_range[1]:.2f}\n")
                f.write(f"- **预期收益:** {alloc.expected_return:.1%}\n")
                f.write(f"- **止损价:** ¥{alloc.stop_loss:.2f}\n")
                f.write(f"- **风险收益比:** {alloc.risk_reward_ratio:.2f}\n")
                f.write(f"- **置信度:** {alloc.confidence:.0%}\n\n")
                f.write(f"**理由:** {alloc.reasoning}\n\n")
        else:
            f.write("**操作总结:** 当前无需操作，维持现有仓位\n\n")

        if decision.warnings:
            f.write(f"## ⚠️ 风险提示\n\n")
            for warning in decision.warnings:
                f.write(f"- {warning}\n")
            f.write("\n")

        # v3.5 S4：主线续航评估
        mainline_endurance = getattr(decision, "mainline_endurance", [])
        if mainline_endurance:
            f.write(f"## 📊 主线续航评估（{len(mainline_endurance)} 个家族，启发式）\n\n")
            band_emoji = {"inertia": "🟢", "divergence": "🟡", "topping_risk": "🔴"}
            for endurance in mainline_endurance:
                emoji = band_emoji.get(endurance.endurance_band, "⚪")
                f.write(f"### {emoji} {endurance.name}\n\n")
                f.write(f"- **波次天数:** {endurance.wave_days} 天\n")
                f.write(f"- **续航区间:** {endurance.endurance_band}\n")
                f.write(f"- **成员数:** {endurance.member_count}（RRG leading: {endurance.rrg_leading_count}）\n")
                f.write(f"- **家族共振:** {endurance.family_resonance:.2f}\n")
                f.write(f"- **资金立场:** {endurance.capital_stance}\n")
                f.write(f"- **催化剂:** {'✓' if endurance.has_catalyst else '✗'}\n")
                if endurance.crowded:
                    f.write(f"- **拥挤警告:** 家族拥挤\n")
                if endurance.max_overheat > 0:
                    f.write(f"- **过热严重度:** {endurance.max_overheat:.2f}\n")

                if endurance.tiers.get("veteran") or endurance.tiers.get("mid") or endurance.tiers.get("new"):
                    f.write(f"- **梯队分层:** ")
                    tier_parts = []
                    if endurance.tiers.get("veteran"):
                        tier_parts.append(f"老龙头({len(endurance.tiers['veteran'])})")
                    if endurance.tiers.get("mid"):
                        tier_parts.append(f"中生代({len(endurance.tiers['mid'])})")
                    if endurance.tiers.get("new"):
                        tier_parts.append(f"新补涨({len(endurance.tiers['new'])})")
                    f.write(" / ".join(tier_parts) + "\n")

                if endurance.support_signals:
                    f.write(f"- **支撑信号:** {', '.join(endurance.support_signals)}\n")
                if endurance.warning_signals:
                    f.write(f"- **警示信号:** {', '.join(endurance.warning_signals)}\n")
                f.write(f"- **次日观察:** {endurance.exit_watch}\n\n")

        # P4：埋伏持仓退出信号
        ambush_exits = getattr(decision, "ambush_exit_signals", [])
        if ambush_exits:
            f.write(f"## 🔍 埋伏退出信号（{len(ambush_exits)} 条）\n\n")
            tag_emoji = {"drift": "📈", "fade": "🔔", "binary": "⚖️"}
            for exit_info in ambush_exits:
                tag = exit_info.get("category_tag", "?")
                emoji = tag_emoji.get(tag, "•")
                f.write(
                    f"- {emoji} **{exit_info.get('symbol', '')}** "
                    f"({exit_info.get('sector', '')}/{tag}): "
                    f"`{exit_info.get('exit_signal', '')}` — "
                    f"{exit_info.get('reason', '')}\n"
                )
            f.write("\n")

        f.write(f"## 推理总结\n\n")
        f.write(f"{decision.reasoning}\n")

    logger.info(f"[Archive] Phase 2 交易建议已生成: {trading_md_path}")

    # 3. 覆盖写 Phase 2 reasoning 到 reasoning.md
    # D-P6（A-P0-8 子任务）: Phase 2 同样遵守「末版为准」，同日重跑时覆盖旧的 Node 7 段
    reasoning_path = output_dir / "reasoning.md"
    _append_phase2_reasoning(reasoning_path, decision)
    logger.info(f"[Archive] Phase 2 reasoning 已写入: {reasoning_path}")

    logger.info(f"[Archive] Phase 2 决策已存档: {output_path}")


def load_phase2_decision(run_date: date) -> Optional["PortfolioDecision"]:
    """
    加载 Phase 2 决策

    Args:
        run_date: 运行日期

    Returns:
        PortfolioDecision 或 None（如果文件不存在）
    """
    from src.got.schemas import PortfolioDecision

    base_dir = _default_base_dir()
    date_str = run_date.strftime("%Y%m%d")
    decision_path = base_dir / date_str / "portfolio_decision.json"

    if not decision_path.exists():
        logger.debug(f"[Archive] Phase 2 决策不存在: {decision_path}")
        return None

    try:
        data = json.loads(decision_path.read_text(encoding="utf-8"))
        decision = PortfolioDecision(**data)
        logger.info(f"[Archive] Phase 2 决策已加载: {decision_path}")
        return decision
    except Exception as e:
        logger.error(f"[Archive] Phase 2 决策加载失败: {e}")
        return None


def load_intraday_shadow_record(
    run_date: date,
    base_dir: Optional[Path] = None,
) -> Optional["IntradayShadowRecord"]:
    """加载当日盘中闸门影子观测汇总（data/got_daily/YYYYMMDD/intraday/summary.json）。

    Phase 6-1 影子期：供回放/复盘读取，生产决策面零消费。
    """
    from src.got.schemas import IntradayShadowRecord

    base_dir = base_dir or _default_base_dir()
    date_str = run_date.strftime("%Y%m%d")
    summary_path = base_dir / date_str / "intraday" / "summary.json"

    if not summary_path.exists():
        logger.debug(f"[Archive] 盘中闸门影子汇总不存在: {summary_path}")
        return None

    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
        record = IntradayShadowRecord.model_validate(data["record"])
        logger.info(f"[Archive] 盘中闸门影子汇总已加载: {summary_path}")
        return record
    except Exception as e:
        logger.error(f"[Archive] 盘中闸门影子汇总加载失败: {e}")
        return None


# =============================================================================
# 回放 harness（A1：共享回放上下文）
# =============================================================================

_CONTEXT_MODEL_MAP = {
    "market": MarketContext,
    "sector": SectorContext,
    "capital": CapitalContext,
    "news": NewsContext,
    "sentiment": SentimentContext,
    "unified": UnifiedContext,
}


def _attach_defensive_supply(ctx: object, archive_dir: Path) -> None:
    """回放时挂载 `defensive_supply.json`（存在才挂；缺失不改变任何 v2 行为）。"""
    path = archive_dir / "defensive_supply.json"
    if not path.exists():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[Archive] defensive_supply.json 读取失败（已忽略）: %s", exc)
        return
    if isinstance(payload, dict):
        setattr(ctx, "defensive_supply", payload)


def load_daily_contexts(
    run_date: date,
    *,
    base_dir: Optional[Path] = None,
) -> dict[str, object]:
    """从 data/got_daily/YYYYMMDD/ 加载 6 个 Context JSON 并反序列化为 pydantic 对象。

    用于回放 harness：把归档数据还原为 AggregatorNode.run() 的输入。

    Args:
        run_date: 回放日期
        base_dir: 归档根目录（默认 data/got_daily/）

    Returns:
        dict: {"market": MarketContext, "sector": SectorContext, ...}
              缺失的文件会记 warning 并跳过（不 raise）

    Raises:
        FileNotFoundError: 日期目录不存在
    """
    base_dir = base_dir or _default_base_dir()
    date_str = run_date.strftime("%Y%m%d")
    archive_dir = base_dir / date_str

    if not archive_dir.exists():
        raise FileNotFoundError(f"[Archive] 回放目录不存在: {archive_dir}")

    result = {}
    for key, filename in CONTEXT_FILES.items():
        filepath = archive_dir / filename
        if not filepath.exists():
            logger.warning("[Archive] 回放文件缺失（跳过）: %s", filepath)
            continue
        try:
            data = json.loads(filepath.read_text(encoding="utf-8"))
            if key == "sector":
                # v1 归档（无 features 键）→ 只读投影；生产路径只写 v2
                from src.got.node2.legacy_v1 import is_v1_payload, sector_context_from_v1

                if is_v1_payload(data):
                    result[key] = sector_context_from_v1(data)
                    _attach_defensive_supply(result[key], archive_dir)
                    logger.info("[Archive] sector.json 为 v1 结构，已按 v1 reader 投影为 node2.v2")
                    continue
            model_cls = _CONTEXT_MODEL_MAP[key]
            result[key] = model_cls(**data)
            if key == "sector":
                _attach_defensive_supply(result[key], archive_dir)
        except Exception as e:
            logger.error("[Archive] 回放文件加载失败 %s: %s", filepath, e)

    logger.info("[Archive] 回放数据已加载: %s — %d/%d 个 Context",
                date_str, len(result), len(CONTEXT_FILES))
    return result

