"""Node 2 特征：截面百分位指标、强度分、RRG、启动/过热/破位信号、动量与吸收分。"""

from __future__ import annotations

import numpy as np
import os
import pandas as pd
from src.got.indicators import accumulation_score, ad_distribution_signal, ad_line_confirmation, bb_width_percentile, calculate_macd, clip, volume_vcv
from src.got.schemas import MarketContext, OverheatSeverity, RRGQuadrant
from typing import Any, Optional
import logging
from src.got.node2.constants import STRENGTH_FACTORS, STRENGTH_WEIGHTS

logger = logging.getLogger(__name__)


class FeaturesMixin:
    """Node 2 特征：截面百分位指标、强度分、RRG、启动/过热/破位信号、动量与吸收分。"""

    @staticmethod
    def _measure_trend_window(
        df: pd.DataFrame,
        *,
        r5_pct: Optional[float] = None,
    ) -> dict:
        """单窗口趋势测量（唯一口径，供 early_watch / launch 通道 / lifecycle 共用）。

        至少 21 根有效收盘，返回
        `close, ma20, r5, r10, high20_dist, above_ma20, r5_pct`：
        - `r5  = close[-1]/close[-6]-1`
        - `r10 = close[-1]/close[-11]-1`
        - `high20_dist = close[-1]/max(high[-20:])-1`（无有效 high 回退 close）
        - `r5_pct` 由调用方用**同一完整快筛宇宙**算好后传入，缺则 None。

        数据不足/异常时全部返回 None（不伪造 0 值，避免被读成「趋势破坏」）。
        """
        empty = {
            "close": None, "ma20": None, "r5": None, "r10": None,
            "high20_dist": None, "above_ma20": None, "r5_pct": r5_pct,
            "ma20_slope": None,
        }
        if df is None or len(df) < 21:
            return empty
        try:
            close = df["close"]
            last = float(close.iloc[-1])
            if not np.isfinite(last) or last <= 0:
                return empty
            c6 = float(close.iloc[-6])
            c11 = float(close.iloc[-11])
            ma20 = float(close.iloc[-20:].mean())
            if not np.isfinite(ma20) or ma20 <= 0:
                return empty
            r5 = last / c6 - 1 if c6 > 0 else None
            r10 = last / c11 - 1 if c11 > 0 else None
            high20 = 0.0
            if "high" in df.columns:
                try:
                    high20 = float(df["high"].iloc[-20:].max())
                except (TypeError, ValueError):
                    high20 = 0.0
            if not np.isfinite(high20) or high20 <= 0:
                high20 = float(close.iloc[-20:].max())
            high20_dist = (last / high20 - 1) if high20 > 0 else None
            ma20_slope = None
            if len(close) >= 25:
                try:
                    prev_ma20 = float(close.iloc[-25:-5].mean())
                    if np.isfinite(prev_ma20) and prev_ma20 > 0:
                        ma20_slope = float(ma20 / prev_ma20 - 1)
                except Exception:  # noqa: BLE001 — 斜率失败按缺失处理
                    ma20_slope = None
            return {
                "close": last,
                "ma20": ma20,
                "r5": None if r5 is None else float(r5),
                "r10": None if r10 is None else float(r10),
                "high20_dist": None if high20_dist is None else float(high20_dist),
                "above_ma20": bool(last > ma20),
                "r5_pct": r5_pct,
                "ma20_slope": ma20_slope,
            }
        except Exception as exc:  # noqa: BLE001 — 测量失败不得击穿主链
            logger.debug("[Node 2] 趋势窗口测量失败: %s", exc)
            return empty

    @staticmethod
    def _compute_rrg(
        strength_score: float,
        prev_trend: Optional[dict],
        all_scores_today: Optional[list[float]],
    ) -> RRGQuadrant:
        """RRG 四象限分类（替代旧的 launch/overheat/lifecycle 三套状态系统）。

        RS-Ratio: 当前 strength_score 在全截面中的百分位排名（趋势强度）
        RS-Momentum: strength_score 的时序变化率（动量方向）

        关键机制：动量领先趋势——momentum 转向是趋势转向的早期预警信号。
        - Improving（低 ratio + 高 momentum）→ 即将进入 Leading
        - Weakening（高 ratio + 低 momentum）→ 即将进入 Lagging

        2026-08-17 状态机校准：rs_ratio/rs_momentum 经 3 日 EMA 平滑后再判象限，
        原始值存 rs_ratio_raw/rs_momentum_raw 供诊断。

        论文依据：
        - Minervini 2016: Relative Rotation Graph 四象限
        - Janssen 2020: RS 动量领先 RS 趋势（早期预警）
        - Ekström et al.: 最优动量退出概率 P(θ≤t|data) 随持续性递增
        """
        # ── RS-Ratio: 截面百分位排名 ──
        if all_scores_today and len(all_scores_today) > 1:
            # 计算 strength_score 在全部板块中的百分位
            below = sum(1 for s in all_scores_today if s < strength_score)
            rs_ratio = below / len(all_scores_today)
        else:
            rs_ratio = 0.5  # 无截面数据时默认中位

        # ── RS-Momentum: 时序变化率 ──
        trajectory = prev_trend.get("strength_trajectory", []) if prev_trend else []
        if len(trajectory) >= 3:
            # 用 trajectory 的最后 3-5 天斜率估算 momentum
            recent = trajectory[-5:] if len(trajectory) >= 5 else trajectory[-3:]
            slope = (recent[-1] - recent[0]) / len(recent)
            # 归一化：±5分/天 → ±1.0，映射到 [0, 1]
            rs_momentum = max(0.0, min(1.0, 0.5 + slope / 10.0))
        else:
            rs_momentum = 0.5  # 无历史数据时默认中性

        # ── 3 日 EMA 平滑（吸收单日截面噪音，防"一夜蒸发"）──
        prev_ratio_ema = prev_trend.get("rrg_ratio_ema") if prev_trend else None
        prev_momentum_ema = prev_trend.get("rrg_momentum_ema") if prev_trend else None
        ratio_ema = FeaturesMixin._ema_smooth(prev_ratio_ema, rs_ratio)
        momentum_ema = FeaturesMixin._ema_smooth(prev_momentum_ema, rs_momentum)

        # ── 象限判定（用平滑值）──
        if ratio_ema >= 0.5 and momentum_ema >= 0.5:
            quadrant = "leading"
        elif ratio_ema < 0.5 and momentum_ema >= 0.5:
            quadrant = "improving"
        elif ratio_ema >= 0.5 and momentum_ema < 0.5:
            quadrant = "weakening"
        else:
            quadrant = "lagging"

        return RRGQuadrant(
            rs_ratio=round(ratio_ema, 3),
            rs_momentum=round(momentum_ema, 3),
            quadrant=quadrant,
            rs_ratio_raw=round(rs_ratio, 3),
            rs_momentum_raw=round(rs_momentum, 3),
        )

    def _calculate_raw_metrics(
        self,
        df: pd.DataFrame,
        sector_info: dict,
    ) -> dict[str, float]:
        """计算 4 维原始指标（未归一化，用于截面排名）。

        Node 2 v2：替代旧的 _calculate_strength（5维 clip 归一化）。
        原始值后续由 _apply_cross_sectional_ranking() 转为百分位排名。
        """
        close = df["close"]
        amount = df["amount"] if "amount" in df.columns else None

        # --- 1. 价格动量 (price_momentum) — 5 日涨幅 ---
        if len(close) >= 5:
            pm_raw = close.iloc[-1] / close.iloc[-5] - 1
        else:
            pm_raw = 0.0

        # --- 2. 量能扩张 (turnover_expansion) — 5d 均值 / 20d 均值 ---
        if amount is not None and len(amount) >= 20:
            avg_5d = amount.iloc[-5:].mean()
            avg_20d = amount.iloc[-20:].mean()
            te_raw = avg_5d / avg_20d if avg_20d > 0 else 1.0
        elif amount is not None and len(amount) >= 5:
            avg_5d = amount.iloc[-5:].mean()
            avg_all = amount.mean()
            te_raw = avg_5d / avg_all if avg_all > 0 else 1.0
        else:
            te_raw = 1.0

        # --- 3. 相对强度 (relative_strength) — 20 日涨幅 ---
        if len(close) >= 20:
            rs_raw = close.iloc[-1] / close.iloc[-20] - 1
        else:
            rs_raw = 0.0

        # --- 4. 宽度健康度 (breadth_health) — 上涨家数占比 ---
        up_count = sector_info.get("up_count", 0)
        down_count = sector_info.get("down_count", 0)
        total = up_count + down_count
        bh_raw = up_count / total if total > 0 else 0.5

        return {
            "price_momentum": pm_raw,
            "turnover_expansion": te_raw,
            "relative_strength": rs_raw,
            "breadth_health": bh_raw,
        }

    @staticmethod
    def _apply_cross_sectional_ranking(
        all_raw: list[dict[str, float]],
    ) -> list[dict[str, float]]:
        """将原始指标转为截面百分位排名（0-1）。

        每个维度独立排名：值越大 → 百分位越高。
        优势：牛市/熊市都能区分强中弱，不受量纲影响。
        """
        from src.got.indicators import cross_sectional_rank

        if not all_raw:
            return []

        dimensions = list(STRENGTH_FACTORS)
        n = len(all_raw)

        # 按维度提取原始值
        dim_values: dict[str, dict[int, float]] = {dim: {} for dim in dimensions}
        for i, raw in enumerate(all_raw):
            for dim in dimensions:
                dim_values[dim][i] = raw.get(dim, 0.0)

        # 截面排名
        dim_ranks: dict[str, dict[int, float]] = {}
        for dim in dimensions:
            dim_ranks[dim] = cross_sectional_rank(dim_values[dim])

        # 重组为 per-board 百分位指标
        ranked: list[dict[str, float]] = []
        for i in range(n):
            ranked.append({
                dim: round(dim_ranks[dim].get(i, 0.5), 3)
                for dim in dimensions
            })
        return ranked

    @staticmethod
    def _calc_volume_price(df: pd.DataFrame, lookback: int = 5) -> float:
        """量价关系评分: [-1, 1]。"""
        if len(df) < lookback + 1:
            return 0.0

        price_change = df["close"].iloc[-1] - df["close"].iloc[-lookback]
        volume_avg = df["volume"].rolling(lookback).mean().iloc[-1]
        volume_cur = df["volume"].iloc[-1]
        vol_ratio = volume_cur / volume_avg if volume_avg > 0 else 1.0

        if price_change > 0:
            return 1.0 if vol_ratio > 1.2 else 0.3
        elif price_change < 0:
            return -1.0 if vol_ratio > 1.2 else -0.3
        return 0.0

    @staticmethod
    def _estimate_capital_flow(df: pd.DataFrame) -> Optional[float]:
        """基于成交额变化估算资金流向（亿元）。"""
        if len(df) < 6:
            return None
        recent = df["amount"].iloc[-1]
        avg_amount = df["amount"].iloc[-6:-1].mean()
        if avg_amount <= 0:
            return None
        return (recent - avg_amount) / 1e8

    @staticmethod
    def _calc_ma60_bias(df: pd.DataFrame) -> Optional[float]:
        """60 日均线乖离：`close / mean(close[-60:]) - 1`。

        与离线审计 `c_ma60_bias` 同式；不足 60 根、窗口含 NaN 或均值非正
        返回 None（不伪造 0），由 Node 6 短名单回退旧融合。
        """
        if df is None or "close" not in df.columns or len(df) < 60:
            return None
        try:
            close = df["close"].iloc[-60:]
            if close.isna().any():
                return None
            last = float(close.iloc[-1])
            ma60 = float(close.mean())
            if not np.isfinite(last) or not np.isfinite(ma60) or ma60 <= 0:
                return None
            return float(last / ma60 - 1.0)
        except Exception as exc:  # noqa: BLE001 — 因子失败不得击穿 Node 2
            logger.debug("[Node 2] ma60_bias 计算失败: %s", exc)
            return None

    @staticmethod
    def _calc_strength_score(indicators: dict[str, float]) -> float:
        """4 维百分位加权 → 0-100 分。

        Node 2 v2：indicators 已经是 0-1 百分位排名，直接加权 × 100。
        """
        raw = sum(
            indicators.get(dim, 0.5) * w
            for dim, w in STRENGTH_WEIGHTS.items()
        )
        return raw * 100.0

    @staticmethod
    def _ema_smooth(prev_value: Optional[float], raw_value: float, alpha: float = 0.5) -> float:
        """3 日 EMA 平滑（2026-08-17 状态机校准）。

        N=3 → alpha = 1 - exp(-2/(N+1)) ≈ 0.5；首日（无前值）取原始值。
        目的：吸收日频截面排名单日噪音——StockCharts 指出日频 RRG 是周频趋势的
        "短期 hiccup"，单日被其他板块挤压不应一次性翻转象限状态（黄金 08-13 教训）。
        """
        if prev_value is None:
            return raw_value
        return alpha * raw_value + (1.0 - alpha) * prev_value

    @staticmethod
    def _compute_momentum_state(
        rrg: Optional[RRGQuadrant],
        prev_trend: Optional[dict],
    ) -> tuple[Optional[str], Optional[float]]:
        """MEG 动能衰竭三态（§7.3 层1信号）。

        decay_2d = (ema[t] - ema[t-2]) / ema[t-2]，与回测口径完全一致（DB 连续 rrg_momentum_ema）：
        - ema[t]   = rrg.rs_momentum（_compute_rrg 刚算的当日 3 日 EMA 平滑值）
        - ema[t-1] = prev_trend['momentum_trajectory'][-1]
        - ema[t-2] = prev_trend['momentum_trajectory'][-2]（_load_all_sector_trends 已 limit(7) 载入）
        三态：snap(decay_2d≤阈值) / stall(ema[t]<ema[t-1]) / thrust(其余)。
        数据不足（无 t-2）返回 (None, None)，下游门自动豁免 → 缺省零行为变化。

        回测证真（2026-10-08，§7.8.1）：acceleration+snap 板块 T+5 横截面超额 -3.07%、
        snap-thrust 差 -2.54%（Welch t=-3.28, p=0.001），立案案例 880952 芯片 9/23 命中 -9.41%。
        """
        if rrg is None:
            return None, None
        ema_t = getattr(rrg, "rs_momentum", None)
        traj = (prev_trend or {}).get("momentum_trajectory") or []
        ema_t2 = traj[-2] if len(traj) >= 2 else None
        ema_t1 = traj[-1] if len(traj) >= 1 else None
        if ema_t is None or ema_t2 is None or ema_t2 == 0:
            return None, None
        decay_2d = (ema_t - ema_t2) / ema_t2
        decay_th = float(os.getenv("GOT_MOM_EXHAUST_DECAY", "-0.30"))
        if decay_2d <= decay_th:
            state = "snap"
        elif ema_t1 is not None and ema_t < ema_t1:
            state = "stall"
        else:
            state = "thrust"
        return state, round(decay_2d, 3)

    def _detect_launch_signal(
        self, df: pd.DataFrame, sector_info: dict, market_direction: str = "分化",
    ) -> dict[str, Any]:
        """检测板块启动信号。

        硬门槛（全部通过才触发）：
        1. 突破: close[-1] > max(high[-21:-1]) × 1.005  # 20日突破 + 0.5% buffer
        2. 放量: volume[-1] > volume_ma5 × 1.5           # 5日均量 × 1.5
        3. 站上 MA20: close[-1] > ma20

        6 维软打分（新增 ad_confirmation）：
        consolidation(0.20) + volume_expansion(0.25) + price_strength(0.15)
        + trend_alignment(0.15) + breadth(0.10) + ad_confirmation(0.15)

        R1: Regime-Dependent 阈值自适应（Mokhtarian et al. 2024; Alexiou & Tyagi 2020）
        市场方向    启动门槛(strong)  启动门槛(weak)
        普涨(calm)     0.50              0.35
        分化(transition) 0.75              0.55
        普跌(turbulent)  0.80              0.65

        论文依据：
        - Brock et al. 1992: band filter 减少 whipsaw
        - IEEE 2026: <1.5x 量能视为假突破概率高
        - A/D Line 确认：突破真伪的核心判据（65-72% 准确率）
        """
        if len(df) < 20:
            return {"triggered": False, "level": "none", "score": 0.0, "dimensions": {}}

        close = df["close"]
        high = df["high"]
        volume = df["volume"]

        # --- 3 硬门槛 ---
        # L1: 突破 20 日高点 + 0.5% buffer（Brock et al. 1992: band filter）
        high_20d = high.iloc[-21:-1].max() if len(high) >= 21 else high.iloc[:-1].max()
        if close.iloc[-1] <= high_20d * 1.005:
            return {"triggered": False, "level": "none", "score": 0.0, "dimensions": {}}

        # L2: 量能确认: 当日成交量 ≥ 5 日均量 × 1.5（IEEE 2026: 假突破阈值）
        vol_ma5 = volume.iloc[-6:-1].mean() if len(volume) >= 6 else volume.iloc[:-1].mean()
        if vol_ma5 <= 0 or volume.iloc[-1] < vol_ma5 * 1.5:
            return {"triggered": False, "level": "none", "score": 0.0, "dimensions": {}}

        # 3. 站上 MA20
        ma20 = close.rolling(20).mean().iloc[-1]
        if close.iloc[-1] <= ma20:
            return {"triggered": False, "level": "none", "score": 0.0, "dimensions": {}}

        # --- 6 维软打分（各 0-1）---
        dims = {
            "consolidation": self._calc_consolidation_score(df),
            "volume_expansion": self._calc_volume_expansion_score(volume, vol_ma5),
            "price_strength": self._calc_price_strength_score(close, high, df["low"]),
            "trend_alignment": self._calc_trend_alignment_score(close),
            "breadth": self._calc_breadth_score(sector_info),
            "ad_confirmation": ad_line_confirmation(df),
        }

        # L6: 加权总分（新增 ad_confirmation 15% 权重）
        weights = {
            "consolidation": 0.20,
            "volume_expansion": 0.25,
            "price_strength": 0.15,
            "trend_alignment": 0.15,
            "breadth": 0.10,
            "ad_confirmation": 0.15,
        }
        score = sum(dims[k] * weights[k] for k in weights)

        # R1: Regime-Dependent 阈值
        if market_direction == "普涨":
            strong_threshold = 0.50
            weak_threshold = 0.35
        elif market_direction == "普跌":
            strong_threshold = 0.80
            weak_threshold = 0.65
        else:  # 分化
            strong_threshold = 0.75
            weak_threshold = 0.55

        if score >= strong_threshold:
            level = "strong_launch"
        elif score >= weak_threshold:
            level = "weak_launch"
        else:
            level = "none"

        return {
            "triggered": level != "none",
            "level": level,
            "score": round(score, 3),
            "dimensions": {k: round(v, 3) for k, v in dims.items()},
        }

    @staticmethod
    def _calc_consolidation_score(df: pd.DataFrame) -> float:
        """整理充分度: Bollinger 带宽百分位排名。

        L4 优化：改为布林带宽百分位（越低 = 越压缩 = 分数越高）
        论文依据：Bollinger squeeze 在 bottom 10-20th percentile 时突破爆发力最强
        """
        bb_pct = bb_width_percentile(df, period=20, lookback=252)
        # bb_pct 越低 → 越压缩 → 分数越高
        # bottom 20th → score=1.0, bottom 50th → score=0.0
        return clip(1.0 - bb_pct / 0.5, 0, 1)

    @staticmethod
    def _calc_volume_expansion_score(volume: pd.Series, vol_ma3: float) -> float:
        """量能扩张度: 量比越大越好, 但天量(>5x)扣分。"""
        if vol_ma3 <= 0:
            return 0.0
        vol_ratio = volume.iloc[-1] / vol_ma3

        if vol_ratio < 1.5:
            return 0.0
        elif vol_ratio <= 3.0:
            # 1.5 → 0, 3.0 → 1.0, 线性插值
            return (vol_ratio - 1.5) / 1.5
        elif vol_ratio <= 5.0:
            return 1.0
        else:
            # 天量扣分: 5.0 → 1.0, 8.0+ → 0.3
            return clip(1.0 - (vol_ratio - 5.0) / 3.0, 0.3, 1.0)

    @staticmethod
    def _calc_price_strength_score(
        close: pd.Series, high: pd.Series, low: pd.Series,
    ) -> float:
        """价格强度: 当前价在 20 日区间中的位置。"""
        if len(close) < 20:
            return 0.5

        high_20 = high.iloc[-20:].max()
        low_20 = low.iloc[-20:].min()
        price_range = high_20 - low_20
        if price_range <= 0:
            return 0.5

        return clip((close.iloc[-1] - low_20) / price_range, 0, 1)

    @staticmethod
    def _calc_trend_alignment_score(close: pd.Series) -> float:
        """均线排列度: MA20 斜率 + MA5/MA20 偏离度的加权。

        L5 优化：从简单排列顺序改为 MA 斜率，直接衡量动量方向和强度。
        理由：仅看 MA5>MA10>MA20 粒度太粗，斜率能区分强趋势和弱趋势。
        """
        if len(close) < 20:
            return 0.5

        ma5 = close.rolling(5).mean().iloc[-1]
        ma20 = close.rolling(20).mean()

        if pd.isna(ma5) or len(ma20.dropna()) < 6:
            return 0.5

        ma20_last = ma20.iloc[-1]
        ma20_5d_ago = ma20.iloc[-5] if len(ma20) >= 5 else ma20.iloc[0]

        if pd.isna(ma20_last) or pd.isna(ma20_5d_ago) or ma20_5d_ago <= 0:
            return 0.5

        # MA20 斜率：5日变化率，映射到 [-2%, +2%] → [0, 1]
        slope = (ma20_last - ma20_5d_ago) / ma20_5d_ago
        slope_score = clip((slope + 0.02) / 0.04, 0, 1)

        # MA5/MA20 偏离度：短期动量方向
        gap = (ma5 - ma20_last) / ma20_last if ma20_last > 0 else 0
        gap_score = clip((gap + 0.02) / 0.04, 0, 1)

        return 0.6 * slope_score + 0.4 * gap_score

    @staticmethod
    def _calc_breadth_score(sector_info: dict) -> float:
        """宽度: 板块内上涨比例, 0.4→0, 0.7→满分。"""
        up = sector_info.get("up_count", 0)
        down = sector_info.get("down_count", 0)
        total = up + down
        if total == 0:
            return 0.3
        ratio = up / total
        return clip((ratio - 0.4) / 0.3, 0, 1)

    def _detect_overheat_signal(
        self, df: pd.DataFrame, sector_info: dict,
        prev_trend: Optional[dict] = None,
        lifecycle_phase: str = "",
        *,
        episode_age: Optional[int] = None,
    ) -> OverheatSeverity:
        """检测板块过热信号 — 渐进式严重度评分（v2: 9 维度）。

        每个信号输出 0~1 连续分数，加权汇总为 severity。
        severity > 0.5 → exhausted（踢出主线框）
        severity 0.3~0.5 → warning（过热警告，降 confidence）
        severity < 0.3 → normal

        9 维度：
        - D1-D6: 背离型见顶（前置条件: price_near_peak）
        - D7-D9: 高潮型见顶（无前置条件限制）

        Args:
            df: 板块 K 线 DataFrame
            sector_info: 板块信息字典
            prev_trend: 前日趋势记录（legacy 的 D8 主线疲劳判定）
            lifecycle_phase: 生命周期阶段（acceleration/mature/late_stage 等；enabled 传连续相位）
            episode_age: 连续相位的 phase_age（enabled 专用，keyword-only）。
                传入时 D8 改读「相位 + 年龄」，不再读 `prev_trend["mainline_days"]`；
                未传（legacy）时走原逻辑。该口径属于 enabled 的显式新口径，
                在 no-time-weight 臂仍保留，避免把过热风险与时间权重混为一项实验。

        前置条件：背离型维度仅在板块距 60d 高点 ≤10% 时有意义

        论文依据：
        - MACD 背离渐进式（Kang 2023）
        - A/D Line distribution 出现在 72% 重大下跌前（TradeAlgo 2026）
        - 天量滞涨 = 分配信号（Hsu 2016）
        - 极端宽度（>top 15%）后 20 日收益显著低于正常宽度（Harvard SSRN）
        - Minervini 领涨股恶化模式（龙头极端强势 = 高潮信号）
        - O'Neil Stall Day（高位放量滞涨 = 机构派发）
        """
        if len(df) < 20:
            return OverheatSeverity()

        close = df["close"]

        # 60d 高位判定（背离型维度 D1-D6 的前置条件）
        lookback_60d = min(60, len(close))
        high_60d = close.iloc[-lookback_60d:].max()
        price_near_peak = close.iloc[-1] >= high_60d * 0.90
        # v2 修正：非高位不再早退——D1-D6 归零，D7-D9（高潮型）照常计算，
        # 高潮型见顶可发生在板块未近 60d 高点时（计划 §3.3）

        # 20d 价格新高
        price_at_20d_high = close.iloc[-1] >= close.iloc[-20:].max()

        # ── 1. MACD 背离（渐进式，替代旧的 DIF < 前高×0.8 二元判定）──
        divergence_score = 0.0
        if price_near_peak and price_at_20d_high and len(df) >= 30:
            macd_df = calculate_macd(df)
            dif = macd_df["MACD_DIF"]
            dea = macd_df["MACD_DEA"]
            dif_20d_high = dif.iloc[-20:-1].max() if len(dif) >= 21 else dif.iloc[:-1].max()
            if dif_20d_high > 0:
                # DIF 下跌幅度占前高的比例（0~1）
                dif_decline_ratio = (dif_20d_high - dif.iloc[-1]) / dif_20d_high
                # MACD 死叉加分（DIF < DEA = 动能已转负）
                signal_cross = 1.0 if dif.iloc[-1] < dea.iloc[-1] else 0.0
                divergence_score = clip(dif_decline_ratio * 0.7 + signal_cross * 0.3, 0, 1)

        # ── 2. 量能背离（渐进式，替代旧的 volume < 前高×0.7 二元判定）──
        volume_divergence_score = 0.0
        if price_near_peak and price_at_20d_high and len(df) >= 20:
            price_high_idx = close.iloc[-20:].idxmax()
            volume = df["volume"]
            vol_at_price_high = volume.loc[price_high_idx] if price_high_idx in volume.index else 0
            if vol_at_price_high > 0:
                vol_ratio = volume.iloc[-1] / vol_at_price_high
                # 量能越不足前高，分数越高
                if vol_ratio < 0.7:
                    volume_divergence_score = clip((0.7 - vol_ratio) / 0.5, 0.3, 1.0)
                elif vol_ratio < 1.0:
                    volume_divergence_score = clip((1.0 - vol_ratio) / 0.3 * 0.3, 0, 0.3)

        # ── 3. 宽度极端（自适应百分位，替代旧的 up/total > 0.8 硬阈值）──
        breadth_score = 0.0
        up = sector_info.get("up_count", 0)
        down = sector_info.get("down_count", 0)
        total = up + down
        if price_near_peak and total > 0:
            today_breadth = up / total
            # 用板块历史宽度序列做百分位排名
            # 注：板块级 breadth 数据来自 mootdx K 线，此处用简化逻辑：
            # 直接按 today_breadth 值分段评分（0.8→0.5, 0.9→0.8, 0.95→1.0）
            if today_breadth >= 0.95:
                breadth_score = 1.0
            elif today_breadth >= 0.90:
                breadth_score = 0.8
            elif today_breadth >= 0.85:
                breadth_score = 0.5
            elif today_breadth >= 0.80:
                breadth_score = 0.3

        # ── 4. 换手率极端（保留原有逻辑）──
        turnover_score = 0.0
        turnover = sector_info.get("turnover_rate", 0.0)
        if price_near_peak and turnover > 0 and len(df) >= 30:
            amount_series = df["amount"].iloc[-60:] if len(df) >= 60 else df["amount"]
            if len(amount_series) > 10:
                p90 = amount_series.quantile(0.9)
                if df["amount"].iloc[-1] > p90:
                    # 渐进式：超过 P90 越多分数越高
                    excess_ratio = (df["amount"].iloc[-1] - p90) / p90
                    turnover_score = clip(0.5 + excess_ratio * 0.5, 0.5, 1.0)
                elif df["amount"].iloc[-1] > amount_series.quantile(0.75):
                    turnover_score = 0.3

        # ── 5. A/D Line 分配信号（背离型，前置条件：高位）──
        ad_dist = ad_distribution_signal(df) if price_near_peak else False

        # ── 6. 天量滞涨（背离型，前置条件：高位）──
        vol_stall = False
        if price_near_peak and len(df) >= 20 and "amount" in df.columns:
            amount_20d_high = df["amount"].iloc[-20:].max()
            if df["amount"].iloc[-1] >= amount_20d_high * 0.95:
                recent_returns = df["close"].pct_change().tail(5).mean()
                today_return = df["close"].iloc[-1] / df["close"].iloc[-2] - 1
                vol_stall = bool(recent_returns > 0 and today_return < recent_returns * 0.3)

        # ── 7. 龙头极端行为（D7，高潮型，无前置条件）──
        # 优先用预取的真实龙头涨幅；缺失时回退板块 today_change 代理（降级）
        # 耦合条件：仅当 mainline_days >= 3 才计分（启动期龙头涨停是加速起点非高潮）
        # 仅统计上涨：暴跌板块不得计入过热分（过热语义只针对上涨亢奋）
        leader_score = 0.0
        mainline_days = (prev_trend or {}).get("mainline_days", 0)
        today_change = sector_info.get("today_change", 0) or 0
        max_stock_pct = sector_info.get("max_stock_change_pct", 0) or 0
        if mainline_days >= 3:
            if max_stock_pct > 0:
                # 真实成分股数据：涨停阈值按龙头股板块前缀区分（主板10/创科20/北交30）
                limit_pct = self._limit_up_pct_for_code(
                    sector_info.get("max_stock_code", ""),
                )
                if max_stock_pct >= limit_pct - 0.2:      # 龙头涨停（同 _is_limit_up 口径）
                    leader_score = 1.0
                elif max_stock_pct >= limit_pct * 0.8:    # 龙头接近涨停
                    leader_score = 0.7
                elif max_stock_pct >= limit_pct * 0.5:    # 龙头大涨
                    leader_score = 0.3
            elif today_change > 0:
                # 代理口径（预取失败降级）：板块涨幅 ≈ 龙头涨幅 / 1.5~2.0
                if today_change >= 3.5:
                    leader_score = 1.0
                elif today_change >= 2.5:
                    leader_score = 0.7
                elif today_change >= 1.5:
                    leader_score = 0.3

        # ── 8. 主线疲劳（D8，高潮型，无前置条件）──
        # legacy：mainline_days ≥ 5 且仍标 acceleration → 生命周期滞后惩罚
        # enabled：改读连续相位 + phase_age（不读 mainline_days），
        #          launch=0 / expansion(4–7)=.3 / expansion(8–10)=1.0 / mature|decline=1.0 / dormant=0
        fatigue_score = 0.0
        if episode_age is not None:
            if lifecycle_phase in ("mature", "decline"):
                fatigue_score = 1.0
            elif lifecycle_phase == "expansion":
                fatigue_score = 0.3 if episode_age <= 7 else 1.0
            else:
                fatigue_score = 0.0
        elif mainline_days >= 7 and lifecycle_phase == "acceleration":
            fatigue_score = 1.0
        elif mainline_days >= 5 and lifecycle_phase == "acceleration":
            fatigue_score = 0.6
        elif mainline_days >= 5:
            fatigue_score = 0.3

        # ── 9. 成分股追高（D9，高潮型，无前置条件）──
        # 优先用预取的真实占比 pct_stocks_up_gt5；缺失时回退板块宽度代理（降级）
        chase_score = 0.0
        pct_gt5 = sector_info.get("pct_stocks_up_gt5", 0) or 0
        if pct_gt5 > 0:
            if pct_gt5 >= 0.5:            # 半数以上成分股涨 >5%
                chase_score = 1.0
            elif pct_gt5 >= 0.3:
                chase_score = 0.6
            elif pct_gt5 >= 0.15:
                chase_score = 0.3
        else:
            breadth_ratio = up / total if total > 0 else 0.0
            if breadth_ratio >= 0.95 and today_change >= 2.0:
                chase_score = 1.0         # 宽度极端 + 板块大涨 = 追高过热
            elif breadth_ratio >= 0.90 and today_change >= 1.5:
                chase_score = 0.6
            elif breadth_ratio >= 0.85 and today_change >= 1.0:
                chase_score = 0.3

        # ── 加权汇总（v2 Phase 2: 三案例标定后权重，写入 src/config，计划 §3.2/§6）──
        # 标定结果：煤炭 0831 高位场景 → warning；种业 mature/正常加速/启动期涨停 → normal
        from src.config import get_config
        cfg = get_config()
        severity = (
            divergence_score * cfg.overheat_weight_divergence
            + volume_divergence_score * cfg.overheat_weight_volume_divergence
            + breadth_score * cfg.overheat_weight_breadth
            + turnover_score * cfg.overheat_weight_turnover
            + (1.0 if ad_dist else 0.0) * cfg.overheat_weight_ad
            + (1.0 if vol_stall else 0.0) * cfg.overheat_weight_vol_stall
            + leader_score * cfg.overheat_weight_leader
            + fatigue_score * cfg.overheat_weight_fatigue
            + chase_score * cfg.overheat_weight_chase
        )

        if severity > 0.5:
            level = "exhausted"
        elif severity > 0.3:
            level = "warning"
        else:
            level = "normal"

        return OverheatSeverity(
            divergence_score=round(divergence_score, 3),
            volume_divergence_score=round(volume_divergence_score, 3),
            breadth_score=round(breadth_score, 3),
            turnover_score=round(turnover_score, 3),
            ad_distribution=ad_dist,
            volume_stall=vol_stall,
            leader_score=round(leader_score, 3),
            fatigue_score=round(fatigue_score, 3),
            chase_score=round(chase_score, 3),
            severity=round(severity, 3),
            level=level,
        )

    def _compute_break_signals(
        self, df: pd.DataFrame, sector_info: dict,
        prev_trend: Optional[dict] = None,
        lifecycle_phase: str = "",
        *,
        overheat: Optional[OverheatSeverity] = None,
    ) -> tuple[Optional[float], Optional[bool], Optional[float], str]:
        """计算状态机的破位/未破位判据信号。

        返回 (price_chg_5d, above_ma20, high20_pos, overheat_level)。
        price_chg_5d 用真实 5 日涨幅（不随当日截面排名变），是区分
        high_position_cooling（回调未破位）与 exhausted_mainline（破位）的主判据。

        历史不足时返回 None（数据未知），不伪造成 False/1.0：
        - <5 根：price_chg_5d=None；
        - <20 根：above_ma20=None、high20_pos=None（MA20/20 日高算不出来）。
        enabled 据此走 neutral；legacy `_apply_state_machine` 的 `not above_ma20`
        对 None 仍为 True（保持旧行为），但 high20_pos 已加 None 守卫。

        `overheat` 传入时直接用其 level，跳过内部重复检测（enabled 路径：过热对象
        已按「previous phase + next_age」算过一次，不执行两遍 9 维检测）；
        未传（legacy）走原逻辑。
        """
        if df is None or len(df) == 0:
            return None, None, None, "normal"
        close = df["close"]
        # 全部转 native 类型：pandas 比较/除法产出 numpy 标量，沿 context 泄漏进 Phase 2 会崩序列化
        price_chg_5d = (
            float(close.iloc[-1] / close.iloc[-5] - 1.0)
            if len(close) >= 5 and close.iloc[-5] > 0 else None
        )
        if len(close) >= 20:
            ma20 = close.rolling(20).mean().iloc[-1]
            above_ma20 = bool(close.iloc[-1] > ma20) if pd.notna(ma20) else None
        else:
            above_ma20 = None
        if len(close) >= 20:
            max20 = max(close.iloc[-20:])
            high20_pos = float(close.iloc[-1] / max20) if max20 > 0 else None
        else:
            high20_pos = None
        if overheat is not None:
            overheat_level = overheat.level
        else:
            overheat_level = self._detect_overheat_signal(
                df, sector_info,
                prev_trend=prev_trend,
                lifecycle_phase=lifecycle_phase,
            ).level
        return price_chg_5d, above_ma20, high20_pos, overheat_level

    @staticmethod
    def _compute_fast_signals(df: pd.DataFrame) -> tuple[Optional[float], float]:
        """计算 FAST 信号（Goulding et al. 2024 思路）

        FAST 信号用于检测 Rebound（降温后重新上攻），绕过 RRG 的 EMA 滞后。

        Returns:
            (fast_3d_change, volume_ratio):
            - fast_3d_change: 3日累计涨幅(%)，用于检测短期爆发
            - volume_ratio: 量比（今日成交量/5日均量），用于确认资金参与
        """
        fast_3d_change: Optional[float] = None
        volume_ratio = 1.0

        if df is None or len(df) < 5:
            return fast_3d_change, volume_ratio

        try:
            close = df["close"]
            volume = df.get("volume")

            # 3日累计涨幅
            if len(close) >= 4:
                fast_3d_change = ((close.iloc[-1] / close.iloc[-4]) - 1) * 100

            # 量比：今日成交量 / 5日均量
            if volume is not None and len(volume) >= 5:
                vol_today = volume.iloc[-1]
                vol_avg_5d = volume.iloc[-6:-1].mean() if len(volume) >= 6 else volume.iloc[:-1].mean()
                if vol_avg_5d > 0:
                    volume_ratio = vol_today / vol_avg_5d

        except Exception:
            pass

        return fast_3d_change, volume_ratio

    @staticmethod
    def _compute_ambush_score(df: pd.DataFrame, indicators: dict[str, float]) -> float:
        """结构吸筹加权分（0-1）— 从 _check_ambush 拆分，供状态机新埋伏判据复用。

        4 维加权：波动率压缩25% + 机构积累35% + 量能特征25% + 试盘15%，A5 乘法加成。
        返回纯加权分（不含"近3日不跌/量能放大"硬门槛），调用方自行叠加方向/位置条件。

        论文依据：
        - Bollinger squeeze bottom 10-20th percentile = spring coiling
        - 机构积累（量增价平）出现在 68% 的拉升前（TradeAlgo 2026）
        - VCV 上升 = 知情资金介入（Boone & White 2015, Kyle 1985）
        - 压缩 + 量能异常同时出现 → 启动概率最高（spike_scanner 开源项目）
        """
        if len(df) < 20:
            return 0.0

        close = df["close"]
        volume = df["volume"]

        # ① 波动率压缩评分 (25%)
        bb_pct = bb_width_percentile(df, period=20, lookback=252)
        if bb_pct < 0.20:
            compression_score = 1.0
        elif bb_pct < 0.40:
            compression_score = 0.5
        else:
            compression_score = 0.0

        # ② 机构积累评分 (35%)：A/D Line 上升 + 价格横盘
        accum_score = accumulation_score(df)

        # ③ 量能特征评分 (25%)：VCV + 量能放大
        vcv_score = volume_vcv(df, lookback=20)
        vol_expansion = indicators.get("turnover_expansion", 0.5)
        volume_feature_score = clip(vcv_score * 0.6 + vol_expansion * 0.4, 0, 1)

        # ④ 试盘确认评分 (15%)
        last_row = df.iloc[-1]
        te = indicators.get("turnover_expansion", 0.5)
        intraday_range = (
            (last_row["high"] - last_row["low"]) / last_row["close"]
            if last_row["close"] > 0 else 1.0
        )
        bh = indicators.get("breadth_health", 0.5)
        # 放宽振幅阈值（板块级数据波动天然小于个股：2% → 3%）
        probe_score = 1.0 if (te > 0.7 and intraday_range < 0.03 and 0.3 < bh < 0.7) else 0.0

        # 加权汇总
        ambush_score = (
            compression_score * 0.25
            + accum_score * 0.35
            + volume_feature_score * 0.25
            + probe_score * 0.15
        )

        # A5: 压缩 + 量能同时达标 → 乘法加成
        if compression_score >= 0.5 and volume_feature_score >= 0.5:
            ambush_score = min(1.0, ambush_score * 1.3)

        return ambush_score

    @staticmethod
    def _compute_position_scalars(df: pd.DataFrame) -> dict[str, float]:
        """G-A2 位置安全带三标量（backlog §1 row 52 修法③）。

        从板块 K 线预计算 close/high20/ma20，注入 indicators 随 SectorDetail
        落归档；选股侧 `_build_sector_kline_lookup` 读此三键重建安全带判定。
        口径对齐 PLAN_v2 §166 重放校准：20 日高取 **high 列**（旧 lookup 同口径），
        无 high 列或全非正 → 回退 close 列；MA20 用收盘算（§166 同文）。
        短史（<20 根）或 high20 非正 → 空 dict，下游保持 soft-pass 语义。

        Returns:
            {"pos_close": f, "pos_high20": f, "pos_ma20": f}（round 4 位）
        """
        close = df["close"]
        if len(close) < 20:
            return {}
        high20 = 0.0
        if "high" in df.columns:
            high20 = float(df["high"].iloc[-20:].max())
        if pd.isna(high20) or high20 <= 0:
            high20 = float(close.iloc[-20:].max())
        if pd.isna(high20) or high20 <= 0:
            return {}
        ma20 = float(close.rolling(20).mean().iloc[-1])
        if pd.isna(ma20):
            return {}
        return {
            "pos_close": round(float(close.iloc[-1]), 4),
            "pos_high20": round(high20, 4),
            "pos_ma20": round(ma20, 4),
        }

    @staticmethod
    def _get_benchmark_gain(market_context: MarketContext) -> float:
        """从 MarketContext 获取大盘近 20 日涨幅近似值。

        注意：当前用 Node 1 的 tech_growth.score * 10% 近似，精度有限。
        tech_growth.score 是技术面综合评分（趋势/ADX/MACD），不是实际涨幅。
        如需更高精度，应在 MarketContext 中传递大盘实际 20 日涨幅数据。
        """
        score = market_context.tech_growth.score
        # score ∈ [-1, 1], 映射到 [-10%, 10%] 作为近似基准涨幅
        return score * 0.10
