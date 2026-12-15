# -*- coding: utf-8 -*-
"""Node 6 Level 0 全局体制核心（从 `aggregator.py` 抽离）。

本模块只做纯计算，不依赖聚合器实例，供新 Node 6 内核
（`v5_defensive.py` + `semantic_verify.py`）与最终薄壳 `aggregator.py` 共用：

1. `compute_market_regime`：5 节点全局字段 → raw regime_score → regime/risk_budget
2. `apply_regime_state_machine`：跨日确认 + dwell + 迟滞豁免（§7.1）
3. jump penalty 模型（#14 ④）：`apply_regime_jump_model` / `jump_argmin` /
   `raw_threshold_state` / `jump_dwell`
4. `compute_regime_jump_shadow`：影子旁路产物落盘
5. `build_news_override`：`macro_events` → `NewsOverride` 确定性映射
   （替代旧 LLM `_simplified_news_override`）

语义与抽离前逐字对齐：阈值、attack_power 双档熔断、macro_overlay 文本、
状态机 pending/dwell/transition_events/播种、jump λ/θ 全部保持。
"""

import json
import logging
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Optional

from src.got.catalyst_config import (
    REGIME_JUMP_LAMBDA,
    REGIME_JUMP_THETA_BEAR,
    REGIME_JUMP_THETA_BULL,
)
from src.got.indicators import clip
from src.got.node2.constants import _build_frame_group
from src.got.persistence import (
    load_previous_regime_state,
    load_regime_jump_history,
    load_regime_state_history,
    seed_regime_transition_events,
)
from src.got.schemas import (
    CapitalContext,
    MarketContext,
    MarketRegime,
    NewsContext,
    NewsOverride,
    SectorContext,
    SentimentContext,
)

logger = logging.getLogger(__name__)

__all__ = [
    "REGIME_PINNED_EXEMPT_DAYS",
    "apply_regime_jump_model",
    "apply_regime_state_machine",
    "build_news_override",
    "compute_market_regime",
    "compute_regime_jump_shadow",
    "jump_argmin",
    "jump_dwell",
    "raw_threshold_state",
]

# 主线组数口径（族级）：与 `aggregator._build_groups_from_features` 一致。
_LANE_GROUPED = ("mainline",)

# §7.1 振荡修复：连续钉住（情形 3）达该天数后，挂起候选次日再现即豁免确认
# （迟滞豁免）。0910 实态：raw 在 bull↔bear 日日交替，两日确认永不触发，
# 输出被永久钉死；禁用开关 DISABLE_REGIME_OSCILLATION_FIX=true 回退旧行为。
REGIME_PINNED_EXEMPT_DAYS = 3


# =============================================================================
# Level 0: 全局体制
# =============================================================================

def compute_market_regime(
    market: MarketContext,
    sector: SectorContext,
    capital: CapitalContext,
    news: NewsContext,
    sentiment: SentimentContext,
) -> MarketRegime:
    """全局市场环境判断（使用 5 个节点的全局聚合字段）。"""

    # Node 1: 大盘
    adx_value = market.tech_growth.regime_metadata.adx_value
    cross_index_consistency = getattr(market.tech_growth, "cross_index_consistency", 0.5)
    # attack_power（Node 1 综合进攻强度 0-1，Optional 兼容，缺失时 None）
    _market_state = getattr(market, "market_state", None)
    attack_power = getattr(_market_state, "attack_power", None) if _market_state else None

    # Node 2: 板块
    market_direction = sector.market_direction
    # 主线组数口径与 `_build_groups_from_features` 一致（族级），但本函数是纯函数。
    _mainline_families = {
        (f.frame_group or _build_frame_group(f.name))
        for f in (getattr(sector, "features", None) or [])
        if f.lane_hint in _LANE_GROUPED
    }
    mainline_count = len(_mainline_families)

    # Node 3: 资金面
    institutional_score = capital.institutional_score

    # Node 4: 消息面（status 存在且非 normal → 降级/失败新闻不参与 regime 计分）
    _news_status = getattr(news, "status", None)
    _news_available = (
        _news_status is None or str(_news_status).strip().lower() == "normal"
    )
    news_impact_score = news.impact_score if _news_available else 0.0

    # Node 5: 情绪面
    fear_greed = sentiment.fear_greed_index
    sentiment_stage = sentiment.sentiment_stage
    sentiment_momentum = sentiment.sentiment_momentum

    # Regime 判定（规则决策树）
    regime_score = 0.0

    # Node 1: ADX + 趋势
    if adx_value > 25:  # 有趋势
        if market.tech_growth.score > 0.3:
            regime_score += 0.3
        elif market.tech_growth.score < -0.3:
            regime_score -= 0.3
    else:  # 无趋势
        regime_score += market.tech_growth.score * 0.2

    # attack_power 作为 Node 1 第二信号（独立子项，与 ADX 分支叠加）
    # 0.5 中性，±0.1 幅度：attack_power=0.15 → -0.07；attack_power=0.85 → +0.07
    if attack_power is not None:
        regime_score += (attack_power - 0.5) * 0.2

    # Node 2: 板块方向
    if market_direction == "普涨":
        regime_score += 0.3
    elif market_direction == "普跌":
        regime_score -= 0.3
    else:  # 分化
        regime_score += 0.0

    # Node 3: 资金面
    regime_score += institutional_score * 0.2

    # Node 4: 消息面
    # 权重 0.1 → 0.2：国内科技股与海外科技消息联动性极高，
    # 消息面不应是 regime 中最弱的一维（与 Node 3 资金面持平）
    if _news_available:
        regime_score += news_impact_score * 0.2

    # Node 5: 情绪面
    # fear_greed: 0=恐惧, 1=贪婪
    if fear_greed > 0.7:
        regime_score += 0.1  # 贪婪 → 偏多
    elif fear_greed < 0.3:
        regime_score -= 0.1  # 恐惧 → 偏空

    # sentiment_stage 修正
    if sentiment_stage == "euphoria":
        regime_score -= 0.15  # 过度乐观 → 反向修正
    elif sentiment_stage == "capitulation":
        regime_score += 0.15  # 过度悲观 → 反向修正
    elif sentiment_stage == "optimism":
        regime_score += 0.05
    elif sentiment_stage == "pessimism":
        regime_score -= 0.05

    # 情绪动量
    regime_score += sentiment_momentum * 0.1

    # 分类 regime
    regime_score = clip(regime_score, -1.0, 1.0)

    # Node 1 attack_power 双档熔断：技术面极弱时禁止判 bull
    # 依据：Node 2 已有 5 档主线裁剪（<0.15→1 / <0.30→2），Step 1 与之对齐
    # 9月回测：attack_power 0.16-0.17 时 Node 6 判 bull 导致 bear 市场采 bull 仓位
    # 单档熔断只能压到 transition（bear 需 score<-0.3），无法触发 bear -5% stop_loss
    if os.getenv("GOT_WINRATE_STEP1_ENABLED", "1") == "1" and attack_power is not None:
        if attack_power < 0.15 and regime_score > -0.35:
            # 档 1：crash_override 区间 → 强制 bear
            logger.info(
                f"[Node 6] attack_power={attack_power:.2f} < 0.15 熔断 → bear "
                f"(原 regime_score={regime_score:.2f})"
            )
            regime_score = min(regime_score, -0.35)
        elif attack_power < 0.30 and regime_score > 0.25:
            # 档 2：Node 2 主线裁剪第 2 档 → 压回 transition
            logger.info(
                f"[Node 6] attack_power={attack_power:.2f} < 0.30 熔断 bull → transition "
                f"(原 regime_score={regime_score:.2f})"
            )
            regime_score = min(regime_score, 0.25)

    if regime_score > 0.3:
        regime = "bull"
    elif regime_score < -0.3:
        regime = "bear"
    else:
        regime = "transition"

    # 风险预算
    if regime == "bull":
        risk_budget = 0.6 + 0.2 * (regime_score - 0.3) / 0.7
    elif regime == "bear":
        risk_budget = 0.3 + 0.2 * (regime_score + 1.0) / 0.7
    else:  # transition
        risk_budget = 0.4 + 0.2 * (regime_score + 0.3) / 0.6

    risk_budget = clip(risk_budget, 0.2, 0.8)

    # 宏观判断文本
    # 机构态度维度口径标注（缺陷③A：DDE 摘除后不再靠 confidence≤0.5 触发，
    # 改用 Node 3 显式置位的 single_dimension——仅剩 sector_flow 一维时诚实标注）
    cal_note = ""
    if getattr(capital, "single_dimension", False):
        cal_note = "（单维资金口径）"
    macro_overlay = (
        f"regime_score={regime_score:.2f}, ADX={adx_value:.0f}, "
        f"板块{market_direction}, 机构态度{institutional_score:+.2f}{cal_note}, "
        f"恐贪={fear_greed:.2f}({sentiment_stage})"
    )

    return MarketRegime(
        regime=regime,
        risk_budget=round(risk_budget, 3),
        adx_value=adx_value,
        cross_index_consistency=cross_index_consistency,
        market_direction=market_direction,
        mainline_count=mainline_count,
        institutional_score=institutional_score,
        news_impact_score=news_impact_score,
        fear_greed=fear_greed,
        sentiment_stage=sentiment_stage,
        sentiment_momentum=sentiment_momentum,
        macro_overlay=macro_overlay,
        # #14 ④：阈值前 raw 分数留痕（jump 模型影子输入 + 归档标定源）
        raw_regime_score=round(regime_score, 4),
    )


def apply_regime_state_machine(
    regime: MarketRegime,
    *,
    today: Optional[date] = None,
) -> MarketRegime:
    """Regime 状态机：跨日记忆 + 转换确认 + dwell 追踪。

    状态转换规则（v2.1 + §7.1 振荡修复）：
    - raw == previous → dwell_days += 1
    - raw != previous 且 raw == transition_pending → 确认切换，dwell_days = 1
    - raw != previous 且 raw != transition_pending → 保持 previous，
      transition_pending = raw（首次出现，待次日确认），pinned_days += 1
    - 迟滞豁免（§7.1 主因修复）：pinned_days ≥ REGIME_PINNED_EXEMPT_DAYS 时，
      当日 raw（≠previous）直接确认为新 regime（放弃两日确认），
      打破 bull↔bear 日日交替导致的确认死锁（交替态下「候选再现」永不
      成立，只有即时确认才能真正脱钉）。脱钉后纯交替信号被迟滞抑制
      （输出锁在首个脱钉值），持续两日的真实信号仍按情形 2 正常确认
    - 冷启动（无归档/缺字段）→ current = raw，dwell_days = 1，不阻塞

    transition_count：近 20 交易日**确认切换事件**数（§7.1 缺陷②修复：
    由状态机自记 transition_events 事件列表作真相源，不再回看输出值
    相邻 diff；旧归档无事件记忆时把 seed_regime_transition_events 迁移种子
    **播种进列表**后继续追加，窗口按日期区间判定（含当日）。
    豁免强切日归档标 regime_switch_exempt=True（与两日确认区分，R2 复盘）。
    DISABLE_REGIME_OSCILLATION_FIX=true 一键回退旧行为（无豁免、
    输出 diff 计数、不记事件；关闭后事件链从迁移种子重建）。

    `today` 仅用于事件日期/窗口上界注入（缺省 `date.today()`），
    归档回读仍由 persistence 层按自身日期选择最近交易日。
    """
    legacy_no_osc_fix = os.environ.get(
        "DISABLE_REGIME_OSCILLATION_FIX", ""
    ).strip().lower() == "true"

    # 加载前日 regime 状态
    prev_state = load_previous_regime_state()

    # 加载 20 日 regime 历史（用于 transition_count 窗口/迁移种子）
    regime_history = load_regime_state_history(days=20)

    raw_regime = regime.regime

    if prev_state is None:
        # 冷启动：无归档或归档中无 regime 字段
        logger.info("[Node 6] Regime 状态机冷启动，无历史归档")
        return regime.model_copy(update={
            "dwell_days": 1,
            "previous_regime": None,
            "transition_count": 0,
            "transition_pending": None,
            "pinned_days": 0,
            "transition_events": None,
        })

    prev_regime = prev_state["regime"]
    prev_dwell = prev_state["dwell_days"]
    prev_pending = prev_state["transition_pending"]
    prev_pinned = int(prev_state.get("pinned_days") or 0)
    prev_events: list[str] = list(
        prev_state.get("transition_events") or []
    )

    # 状态转换判定
    switch_confirmed = False
    exempt_applied = False
    if raw_regime == prev_regime:
        # 情形 1：与昨日相同 → dwell+1，清除 pending，解除钉住
        new_regime = prev_regime
        new_dwell = prev_dwell + 1
        new_pending = None
        new_pinned = 0
    elif raw_regime == prev_pending and (
        legacy_no_osc_fix or prev_pinned < REGIME_PINNED_EXEMPT_DAYS
    ):
        # 情形 2：与 pending 相同 → 确认切换（旧行为在开关开启时原样保留）
        new_regime = prev_pending
        new_dwell = 1
        new_pending = None
        new_pinned = 0
        switch_confirmed = True
        logger.info(
            f"[Node 6] Regime 切换确认: {prev_regime} → {new_regime}"
        )
    elif not legacy_no_osc_fix and prev_pinned >= REGIME_PINNED_EXEMPT_DAYS:
        # 豁免分支（§7.1 核心出口，审核⑧合并原「2-豁免/3-豁免」两分支：
        # 行为完全相同）。日日交替下 pending 每日被换挂、「候选再现」
        # 很少命中；钉住满阈值后直接信任当日 raw（含再现与换挂两种情形）
        new_regime = raw_regime
        new_dwell = 1
        new_pending = None
        new_pinned = 0
        switch_confirmed = True
        exempt_applied = True
        logger.info(
            f"[Node 6] Regime 迟滞豁免切换: {prev_regime} → {new_regime}"
            f"（已钉住 {prev_pinned} 日，直接确认当日信号，放弃两日确认"
            + ("，候选再现）" if raw_regime == prev_pending else "）")
        )
    else:
        # 情形 3：新信号 ≠ pending → 保持昨日，设新 pending，钉住 +1
        new_regime = prev_regime
        new_dwell = prev_dwell + 1
        new_pending = raw_regime
        new_pinned = prev_pinned + 1
        logger.info(
            f"[Node 6] Regime 首次出现: {raw_regime}，待次日确认"
            + (f"（已钉住 {new_pinned} 日）" if new_pinned else "")
        )

    # transition_count（§7.1 缺陷②）：确认切换事件列表在 20 日窗口内的条数。
    # 窗口按**日期区间**判定（历史最早日 ≤ e ≤ 今日）：当日归档在运行时
    # 尚未落盘，按归档成员包含判定会系统性漏计当日事件（审核修正①）
    today_str = (today or date.today()).strftime("%Y%m%d")
    window_lo = regime_history[0][0] if regime_history else None
    if legacy_no_osc_fix:
        # 回退旧行为：输出值相邻 diff 计数，不记事件（None 保留「未迁移」
        # 语义，关闭开关后从种子重建）
        transition_count = sum(
            1 for i in range(1, len(regime_history))
            if regime_history[i][1] != regime_history[i - 1][1]
        )
        events = None
    else:
        events = prev_events
        if prev_state.get("transition_events") is None and not events:
            # 未迁移归档：迁移种子（旧输出相邻 diff）**播种进列表**作
            # 续记真相源——避免切换日整盘丢弃种子致计数一夜归零（审核①）
            events = seed_regime_transition_events(regime_history)
        if switch_confirmed and today_str not in events:
            # 确认切换日记今日事件（幂等：同日重跑不重复 append）
            events = events + [today_str]
        transition_count = sum(
            1 for e in events
            if (window_lo is None or e >= window_lo) and e <= today_str
        )
        # 列表只保留窗口长度，防无限增长（多跑冗余日修剪最早事件）
        max_keep = max(len(regime_history), 1)
        if len(events) > max_keep:
            events = events[-max_keep:]

    return regime.model_copy(update={
        "regime": new_regime,
        "dwell_days": new_dwell,
        "previous_regime": prev_regime,
        "transition_count": transition_count,
        "transition_pending": new_pending,
        "pinned_days": new_pinned,
        # 豁免强切归档标记（R2 复盘区分两日确认 vs 单日强切，审核②）
        "regime_switch_exempt": exempt_applied,
        # 旧行为模式不记事件→None；新行为空列表照落（保留「已迁移」标记）
        "transition_events": events,
    })


# ── #14 ④ jump penalty 模型（backlog §7 #14 拍板 2026-10-15）─────────────
# s_t = argmin_s [ |raw − θ_s| + λ·1{s ≠ s_{t-1}} ]
# 结构性删除两日确认层：切换成本一次性收取，代替「pending 次日再现才确认」。
# transition 作为一个真实状态参与 argmin（0.0 三义拆态归 OPEN-2，本模型暂以
# |raw−0|≤θ 处理 transition 邻域）。

def jump_argmin(raw: float, prev: str, lam: float) -> tuple[str, float]:
    """单步 argmin。返回 (s_t, cost_stay)（cost_stay 供影子观测单调性诊断）。

    θ_transition = 0（三状态对称：|raw−0| 即 transition 邻域距离）。
    tie-break：切换与保持代价相等时保持 s_{t-1}（argmin 取先到者，
    与「不动点优先」的迟滞语义一致，避免等价抖动）。
    """
    costs = {
        "bull": abs(raw - REGIME_JUMP_THETA_BULL),
        "transition": abs(raw - 0.0),
        "bear": abs(raw - REGIME_JUMP_THETA_BEAR),
    }
    costs_prev = costs[prev] if prev in costs else costs["transition"]
    # 保持：无切换成本；切换：+λ
    best_state, best_cost = prev, costs_prev
    for state, cost in costs.items():
        if state == prev:
            continue
        total = cost + lam
        if total < best_cost:  # 严格小于 → tie 保持
            best_state, best_cost = state, total
    return best_state, costs_prev


def apply_regime_jump_model(regime: MarketRegime) -> MarketRegime:
    """jump 模型（生产态，GOT_REGIME_JUMP_PENALTY=1 时替换状态机）。

    - raw 来自 regime.raw_regime_score（缺失时回退 macro_overlay 解析，再缺失
      则按 regime.regime 的阈值中心近似——构造态兜底，不阻塞）。
    - s_t 序列由 raw 序列整体 argmin 重放（锚点日 = 窗口内首个 raw 有效日，
      s_0 = 其阈值态；影子期归档的 regime 是旧状态机输出，不作 jump 续接点）。
    - transition_count 重定义为 20 日窗 jump 切换计数（s_t ≠ s_{t-1} 的事件日列表）。
    - dwell_days 纯观测（连续保持 s 的天数）；pinned/pending/exempt 整层退役恒空。
    """
    raw = regime.raw_regime_score
    if raw is None:
        m = re.search(r"regime_score=(-?\d+\.?\d*)", regime.macro_overlay or "")
        raw = float(m.group(1)) if m else {
            "bull": REGIME_JUMP_THETA_BULL, "transition": 0.0,
            "bear": REGIME_JUMP_THETA_BEAR,
        }.get(regime.regime, 0.0)
    raw = float(raw)

    history = load_regime_jump_history(days=20)

    # 整窗重放：锚点日 = 首个 raw 有效日（s_0 = 阈值态，不收切换成本）；
    # 旧状态机日（raw=None）只以输出 diff 参与事件计数，不续接 s 序列。
    seq_prev = None
    events: list[str] = []
    for row in history:
        if row["raw"] is None:
            if seq_prev is not None and row["regime"] != seq_prev:
                events.append(row["date"])
            seq_prev = row["regime"]
            continue
        if seq_prev is None:
            seq_prev = raw_threshold_state(row["raw"])
            continue
        s_i, _ = jump_argmin(
            row["raw"], seq_prev, REGIME_JUMP_LAMBDA,
        )
        if s_i != seq_prev:
            events.append(row["date"])
        seq_prev = s_i

    # 当日：从重放终态续算；无有效历史时冷启动 s_t = raw 阈值态（无切换成本）
    if seq_prev is None:
        s_t = raw_threshold_state(raw)
        switch_today = False
    else:
        s_t, cost_stay = jump_argmin(
            raw, seq_prev, REGIME_JUMP_LAMBDA,
        )
        switch_today = s_t != seq_prev
    prev = seq_prev if seq_prev is not None else s_t
    today_str = date.today().strftime("%Y%m%d")
    if switch_today and today_str not in events:
        events.append(today_str)

    # dwell：jump 生效段的连续保持天数（从窗口尾部往前数）
    dwell = jump_dwell(history, s_t)

    if switch_today:
        logger.info(
            f"[Node 6] Regime jump 切换: {prev} → {s_t}"
            f"（raw={raw:.2f}, λ={REGIME_JUMP_LAMBDA}, 保持代价={cost_stay:.2f}）"
        )

    return regime.model_copy(update={
        "regime": s_t,
        "dwell_days": dwell,
        "previous_regime": prev,
        "transition_count": len(events),
        "transition_pending": None,
        "pinned_days": 0,
        "transition_events": events,
        "regime_switch_exempt": False,
    })


def raw_threshold_state(raw: float) -> str:
    """raw 阈值态（无记忆基线，与 `compute_market_regime` 三段阈值一致）。"""
    if raw > REGIME_JUMP_THETA_BULL:
        return "bull"
    if raw < REGIME_JUMP_THETA_BEAR:
        return "bear"
    return "transition"


def jump_dwell(history: list[dict], s_t: str) -> int:
    """jump 生效段的连续保持天数：从窗口尾部 往前数 raw 有效日，argmin 重放。

    简化口径：对 raw 有效日直接比较阈值态与 s_t（影子期过渡段足够；jump
    生产生效后归档 regime 即 s_t，历史 regime 直接可比，此处保持重放一致性）。
    """
    dwell = 1
    for row in reversed(history):
        if row["raw"] is None:
            break
        if raw_threshold_state(row["raw"]) == s_t:
            dwell += 1
        else:
            break
    return dwell


def compute_regime_jump_shadow(
    regime: MarketRegime,
    run_date: date,
    *,
    base_dir: Optional[Path] = None,
) -> None:
    """jump 模型影子（GOT_REGIME_JUMP_SHADOW=1 缺省）：只算只落盘，零决策改动。

    与生产状态机并行跑同一 raw 输入，落 `shadow_regime_jump.json`：
    {jump_state, confirmed_state, raw, lambda, agree, switches_20d_jump,
     switches_20d_confirmed, note}。
    转正判据见 docs/got/verification.md 2026-10-15 节（影子 5 交易日）。
    文件写入异常不吞：由调用方（聚合器/编排器）统一包裹处理。
    """
    raw = regime.raw_regime_score
    if raw is None:
        m = re.search(r"regime_score=(-?\d+\.?\d*)", regime.macro_overlay or "")
        raw = float(m.group(1)) if m else None
    if raw is None:
        logger.info("[Node 6] jump 影子：无 raw 分数（旧归档口径），跳过当日观测")
        return
    raw = float(raw)

    jump_hist = load_regime_jump_history(days=20)

    # 整窗重放（与 apply_regime_jump_model 同构）
    seq_prev = None
    jump_switches = 0
    for row in jump_hist:
        if row["raw"] is None:
            if seq_prev is not None and row["regime"] != seq_prev:
                jump_switches += 1
            seq_prev = row["regime"]
            continue
        if seq_prev is None:
            seq_prev = raw_threshold_state(row["raw"])
            continue
        s_i, _ = jump_argmin(row["raw"], seq_prev, REGIME_JUMP_LAMBDA)
        if s_i != seq_prev:
            jump_switches += 1
        seq_prev = s_i

    # 当日 jump 决策
    if seq_prev is None:
        s_t = raw_threshold_state(raw)
        cost_stay = abs(raw - {"bull": REGIME_JUMP_THETA_BULL, "transition": 0.0,
                               "bear": REGIME_JUMP_THETA_BEAR}[s_t])
        switched_today = False
    else:
        s_t, cost_stay = jump_argmin(raw, seq_prev, REGIME_JUMP_LAMBDA)
        switched_today = s_t != seq_prev
    if switched_today:
        jump_switches += 1

    # 对照面：现行状态机 20 日窗确认切换数（transition_events 真相源）
    confirmed_hist = load_regime_state_history(days=20)
    confirmed_switches = sum(
        1 for i in range(1, len(confirmed_hist))
        if confirmed_hist[i][1] != confirmed_hist[i - 1][1]
    )

    record = {
        "date": run_date.strftime("%Y%m%d"),
        "raw": round(raw, 4),
        "lambda": REGIME_JUMP_LAMBDA,
        "theta": {"bull": REGIME_JUMP_THETA_BULL, "transition": 0.0,
                  "bear": REGIME_JUMP_THETA_BEAR},
        "jump_state": s_t,
        "jump_prev": seq_prev if seq_prev is not None else s_t,
        "jump_switched": switched_today,
        "confirmed_state": regime.regime,
        "agree": s_t == regime.regime,
        "switches_20d_jump": jump_switches,
        "switches_20d_confirmed": confirmed_switches,
        "cost_stay": round(cost_stay, 4),
        "note": "影子观测：jump 模型并行计算，零决策改动（#14 ④ 影子 5 交易日判据）",
    }
    root = Path(base_dir) if base_dir is not None else Path("data/got_daily")
    day_dir = root / run_date.strftime("%Y%m%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    out = day_dir / "shadow_regime_jump.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    logger.info(
        "[Node 6] jump 影子: jump=%s confirmed=%s（%s）",
        s_t, regime.regime, "agree" if record["agree"] else "DIVERGE",
    )


# =============================================================================
# Node 4 macro_events → NewsOverride（确定性映射，替代旧 LLM 覆盖）
# =============================================================================

def _coerce_float(value: Any) -> Optional[float]:
    """宽松数值转换：失败返回 None（宏事件行来自归档 dict，字段可能缺失/畸形）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_high_severity(row: dict[str, Any]) -> bool:
    """`impact_level` 数值 ≥2 / 字符串 'high'，或 `impact` 数值 ≥2。"""
    impact_level = row.get("impact_level")
    level_num = _coerce_float(impact_level)
    if level_num is not None and level_num >= 2:
        return True
    if isinstance(impact_level, str) and impact_level.strip().lower() == "high":
        return True
    impact_num = _coerce_float(row.get("impact"))
    return impact_num is not None and impact_num >= 2


def build_news_override(
    news: NewsContext,
    original_position_limit: float,
    *,
    position_delta: float = 0.2,
) -> Optional[NewsOverride]:
    """宏观/政策利空 → 仓位上限下调（确定性规则，零 LLM）。

    命中条件（全部满足）：
    - `macro_events` 行 direction == 'negative'
    - confidence >= 0.70
    - `impact_level` 数值 ≥2 或字符串 'high'，或 `impact` 数值 ≥2

    命中任一行即下调 `position_delta`（默认 0.2）并夹取到 [0, 1]；
    未命中返回 None（保持技术面判断）。
    """
    events = getattr(news, "macro_events", None) or []
    hits: list[dict[str, Any]] = []
    for row in events:
        if not isinstance(row, dict):
            continue
        direction = str(row.get("direction") or "").strip().lower()
        if direction != "negative":
            continue
        confidence = _coerce_float(row.get("confidence"))
        if confidence is None or confidence < 0.70:
            continue
        if not _is_high_severity(row):
            continue
        hits.append(row)

    if not hits:
        return None

    original = float(original_position_limit)
    overridden = clip(original - position_delta, 0.0, 1.0)
    titles = [str(row.get("title") or "") for row in hits]
    return NewsOverride(
        override=True,
        original_position_limit=original,
        overridden_position_limit=overridden,
        validated_events=titles,
        reason=f"macro_events:{len(hits)} 条高置信利空",
    )
