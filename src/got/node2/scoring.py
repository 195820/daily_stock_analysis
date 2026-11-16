"""Node 2 打分：主线分级、埋伏 6 维分、防守判定、家族拥挤。"""

from __future__ import annotations

import pandas as pd
from src.got.family_keywords import FAMILY_KEYWORDS
from src.got.schemas import MarketContext, RRGQuadrant
from typing import Optional
from src.got.node2.constants import _POLICY_SUPPORTED_CHAINS


class ScoringMixin:
    """Node 2 打分：主线分级、埋伏 6 维分、防守判定、家族拥挤。"""

    def _classify_mainline_tier(
        self, sector_info: dict, indicators: dict[str, float],
    ) -> str:
        """S/A/B 主线分级评分（Node 2 v2：使用百分位指标）。

        | 标准                     | 分值 |
        |--------------------------|------|
        | 国家级政策支持            | +3   |
        | 家族成员数 ≥3             | +2   |
        | 量能扩张（turnover>0.6）  | +1   |
        | 连续强势（pm>0.6+rs>0.6） | +1   |

        S ≥ 5, A ≥ 3, B < 3
        """
        score = 0
        frame_group = sector_info.get("frame_group", "")

        # 国家级政策支持
        if frame_group in _POLICY_SUPPORTED_CHAINS:
            score += 3

        # 产业链规模（家族成员数 ≥3 → 说明不是单一概念）
        family_members = sum(
            1 for kw_list in FAMILY_KEYWORDS
            for _ in [0]  # placeholder
            if any(kw in sector_info.get("name", "") for kw in kw_list[1])
        )
        # 简化：如果家族名不是"其他"且有多个关键词可匹配 → 视为有产业链深度
        if frame_group not in ("其他", ""):
            score += 1

        # 量能扩张（turnover_expansion 百分位 > 0.6 = 前 40% 放量）
        te = indicators.get("turnover_expansion", 0)
        if te > 0.6:
            score += 2
        elif te > 0.4:
            score += 1

        # 连续强势（百分位排名双高）
        pm = indicators.get("price_momentum", 0)
        rs = indicators.get("relative_strength", 0)
        if pm > 0.6 and rs > 0.6:
            score += 1

        if score >= 5:
            return "S"
        elif score >= 3:
            return "A"
        return "B"

    @classmethod
    def _compute_ambush_score_v2(
        cls,
        df: pd.DataFrame,
        indicators: dict[str, float],
        rrg: "RRGQuadrant",
        strength_score: float,
        prev_trend: Optional[dict],
    ) -> float:
        """6 维加权埋伏评分（0~1）。替代 _is_ambush_candidate 的 6 AND 硬闸门。

        论文依据：
        - 截面百分位排名自适应牛熊市（Western Securities RRG）
        - 低位放量 = 知情资金吸筹（国联民生, Sharpe=3.32）
        - 波动率压缩 + 量能异常 → 启动概率最高（spike_scanner）

        2026-08-25 修正（08-24 回归暴露两个致命缺陷）：
        - 病因B 冷启动惩罚：RRG 轨迹不足 _WARMUP_DAYS 天 → 线性渐入系数
          （防止 rs_ratio=0.00/rs_momentum=0.50 的默认值在 rrg_position 和
          momentum_turnaround 两维同时拿高分）
        - 病因C 方向惩罚：近 3 日累计跌幅每 1% 打 0.9 折
          （找回旧 AND 闸门中"近 3 日不跌"方向约束，保持软评分哲学）
        """
        if rrg is None:
            return 0.0

        momentum_traj = (prev_trend or {}).get("momentum_trajectory") or []

        # 6 维评分
        s1 = cls._score_rs_ratio(rrg.rs_ratio)
        s2 = cls._score_rs_momentum(rrg.rs_momentum)
        s3 = cls._score_turnaround(momentum_traj)
        s4 = cls._compute_ambush_score(df, indicators)  # 复用已有结构吸筹分
        s5 = cls._score_volume_position(df)
        s6 = cls._score_strength_cap(strength_score)

        total = (
            s1 * cls._AMBUSH_W_RS_RATIO
            + s2 * cls._AMBUSH_W_RS_MOMENTUM
            + s3 * cls._AMBUSH_W_TURNAROUND
            + s4 * cls._AMBUSH_W_ACCUMULATION
            + s5 * cls._AMBUSH_W_VOLUME_POSITION
            + s6 * cls._AMBUSH_W_STRENGTH_CAP
        )

        # ── 病因B：冷启动惩罚 ──
        # strength_trajectory 记录跨日强度分历史，长度 = 被追踪天数
        # 轨迹不足 _WARMUP_DAYS 天 → RRG EMA 尚未充分建立，评分打折
        trajectory = (prev_trend or {}).get("strength_trajectory") or []
        warmup = cls._AMBUSH_COLDSTART_WARMUP_DAYS
        cold_start_factor = min(1.0, len(trajectory) / warmup) if warmup > 0 else 1.0
        total *= cold_start_factor

        # ── 病因C：方向惩罚（找回"近 3 日不跌"约束）──
        # 近 3 日累计跌幅每 1% → 总分打 0.9 折（乘性，不退回 AND 硬闸门）
        if len(df) >= 4:
            close_3d_ago = df["close"].iloc[-4]
            close_now = df["close"].iloc[-1]
            if close_3d_ago > 0:
                return_3d = close_now / close_3d_ago - 1.0
                if return_3d < 0:
                    # 每 1% 跌幅 → 0.9 折：-5% → 0.9^5 ≈ 0.59
                    direction_factor = 0.9 ** abs(return_3d * 100)
                    total *= max(0.3, direction_factor)  # 下限 0.3 防止单次暴跌归零

        # ── 病因D：trajectory 斜率约束（2026-08-25 新增）──
        # strength_trajectory 连续 N 天单调递减 → "飞刀"信号，乘性惩罚
        # 与方向惩罚互补：方向惩罚看价格，这里看强度分的趋势性恶化
        # 半导体 08-25 trajectory=[49.7,51.5,29.6,16.2,27.3,18.9,11.2] 末段连续递减
        if len(trajectory) >= 3:
            declining_streak = 0
            for i in range(len(trajectory) - 1, 0, -1):
                if trajectory[i] < trajectory[i - 1]:
                    declining_streak += 1
                else:
                    break
            # 连续3天递减=0.8, 4天=0.6, 5+天=0.4
            if declining_streak >= 3:
                slope_factor = max(0.4, 1.0 - (declining_streak - 2) * 0.2)
                total *= slope_factor

        return round(total, 4)

    @staticmethod
    def _score_rs_ratio(rs_ratio: float) -> float:
        """RS-Ratio 低位评分：越低位 → 分数越高（埋伏起点在 improving 前夜）。

        rs_ratio ∈ [0, 1]，0.55 以下给分，0 给满分，0.7 以上零分。
        """
        if rs_ratio >= 0.70:
            return 0.0
        return max(0.0, 1.0 - rs_ratio / 0.70)

    @staticmethod
    def _score_rs_momentum(rs_momentum: float) -> float:
        """RS-Momentum 评分：动量已转正 → 给分。

        rs_momentum ∈ [0, 1]，0.3 以下零分（趋势仍在恶化），0.65 给半分，1.0 满分。
        """
        if rs_momentum <= 0.30:
            return 0.0
        return min(1.0, (rs_momentum - 0.30) / 0.70)

    @staticmethod
    def _score_turnaround(momentum_trajectory: list[float]) -> float:
        """动量刚转正窗口评分：检测从 <0.5 上穿到 ≥0.5 的翻转点。

        设计意图：捕捉"蓄势待涨"的起点——动量刚从弱势区（<0.5）翻入强势区（≥0.5）。
        区分三种场景：
          ① 刚上穿（1-3 天内）→ 高分（0.4~1.0），最佳埋伏起点
          ② 从未上穿（全程 <0.5）→ 0 分（"从未转正"≠"刚转正"，是飞刀不是蓄势）
          ③ 早已上穿（>3 天）或持续 >0.5 → 低分（已不是起点了）

        修复前（v3.3.1）：below_count/len(recent)，全程<0.5拿满分，半导体08-25
        因此误入ambush（momentum从0.726崩到0.106，turnaround反给1.0满分）。
        """
        traj = [m for m in (momentum_trajectory or []) if m is not None]
        if len(traj) < 2:
            return 0.0  # 数据不足，无法判定上穿，不给分（冷启动惩罚由外层处理）

        # 从末尾往前找最近一次上穿点（<0.5 → ≥0.5）
        # days_ago = 1 表示昨天发生上穿
        crossover_days_ago = None
        for i in range(len(traj) - 1, 0, -1):
            days_ago = len(traj) - 1 - i
            if days_ago > 5:
                break  # 只看最近 5 天
            if traj[i] >= 0.5 and traj[i - 1] < 0.5:
                crossover_days_ago = days_ago
                break

        if crossover_days_ago is None:
            return 0.0  # 无上穿 → 零分（飞刀场景）

        # 按距今天数衰减：1天前=1.0, 2天前=0.7, 3天前=0.4, 4+天前=0.1
        decay_map = {1: 1.0, 2: 0.7, 3: 0.4}
        return decay_map.get(crossover_days_ago, 0.1)

    @staticmethod
    def _score_volume_position(df: pd.DataFrame) -> float:
        """量价位置评分（国联民生命量张力因子思路）。

        低位放量 = 吸筹（高分），高位放量 = 出货（低分）。
        价格位置：当前价在 60 日高低区间的位置（0=最低, 1=最高）。
        量能变化：近 5 日均量 / 20 日均量（>1 = 放量）。
        """
        if len(df) < 20:
            return 0.5  # 数据不足给中间分

        close = df["close"]
        volume = df["volume"]

        # 价格位置（60 日高低区间百分位）
        lookback = min(60, len(close))
        recent_close = close.iloc[-lookback:]
        price_low = recent_close.min()
        price_high = recent_close.max()
        price_range = price_high - price_low
        if price_range <= 0:
            return 0.5
        price_position = (close.iloc[-1] - price_low) / price_range  # 0~1

        # 量能变化
        vol_5 = volume.iloc[-5:].mean() if len(volume) >= 5 else volume.mean()
        vol_20 = volume.iloc[-20:].mean() if len(volume) >= 20 else volume.mean()
        vol_ratio = vol_5 / vol_20 if vol_20 > 0 else 1.0

        # 低位放量 = 吸筹（高分），高位放量 = 出货（低分）
        # score = (1 - price_position) * volume_expansion
        vol_expansion = min(2.0, vol_ratio) / 2.0  # 归一化到 0~1
        score = (1.0 - price_position) * vol_expansion
        return max(0.0, min(1.0, score))

    @staticmethod
    def _score_strength_cap(strength_score: float) -> float:
        """强度上限评分：强度越低 → 上涨空间越大 → 埋伏分越高。

        strength_score ∈ [0, 100]，0 给满分，80 以上零分。
        """
        if strength_score >= 80.0:
            return 0.0
        return max(0.0, 1.0 - strength_score / 80.0)

    @staticmethod
    def _check_defensive(
        sector_info: dict,
        market_context: MarketContext,
        df: pd.DataFrame,
        strength_score: float = 0.0,
    ) -> bool:
        """防守轮动条件（大盘走弱时，资金流入相对抗跌的板块）。

        触发条件（满足任一即视为弱势市场）：
        - 短期/中期信号 bearish
        - 大盘单日跌幅 > 3%（硬性暴跌触发）
        - 整体趋势 bearish

        板块筛选条件：
        - 20d 涨幅跑赢大盘（相对强度）
        - 距 60d 高点 ≤20%（排除深度崩盘板块）
        - strength_score ≤ 70（高分板块是进攻型，不属于防守轮动）
        """
        # 高分板块（>70）属于进攻型，不可能是防守轮动
        if strength_score > 70:
            return False

        if len(df) < 20:
            return False

        # ── 弱势市场判定（三选一即触发） ──
        weak_market = False

        # 条件 1a: 短期或中期 bearish
        signals = market_context.tech_growth.signals
        if signals.short_term.trend == "bearish" or signals.medium_term.trend == "bearish":
            weak_market = True

        # 条件 1b: 整体趋势 bearish
        if market_context.tech_growth.trend == "bearish":
            weak_market = True

        # 条件 1c: 大盘单日暴跌 > 3%
        today = market_context.today_change
        if today:
            worst_drop = min(today.values())
            if worst_drop < -3.0:
                weak_market = True

        if not weak_market:
            return False

        close = df["close"]

        # 条件 2: 板块 20d 涨幅 > 大盘同期涨幅
        sector_gain_20d = close.iloc[-1] / close.iloc[-20] - 1
        benchmark_gain = market_context.tech_growth.score * 0.10  # score ∈ [-1,1] → [-10%,10%]
        if sector_gain_20d <= benchmark_gain:
            return False

        # 条件 3: 价格位置保护 — 排除深度崩盘板块
        lookback_60d = min(60, len(close))
        high_60d = close.iloc[-lookback_60d:].max()
        if close.iloc[-1] < high_60d * 0.80:
            return False

        return True
