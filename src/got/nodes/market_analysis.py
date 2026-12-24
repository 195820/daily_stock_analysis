"""
Node 1: 大盘分析节点

职责：基于纯技术指标规则，判断各风格方向趋势，决定仓位上限。

设计理念：
- 纯规则驱动：趋势判断由5个技术指标加权打分得出
- 分风格输出：科技成长/中小盘/大盘蓝筹分别判断
- 多时间框架 mini GOT：short/medium/long 三路并行 → 规则检测矛盾 → LLM 研判

数据源：
- 5 个指数 K 线（250日）：上证/沪深300/中证500/创业板/科创50
- 市场宽度：涨跌家数/涨停跌停统计
"""

import asyncio
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

from src.got.schemas import (
    MarketContext,
    MarketStateSignal,
    TechGrowthSignal,
    StyleSignal,
    TimeframeSignals,
    TimeframeGOTResult,
    RegimeMetadata,
    KeyLevels,
    DataQuality,
    Signal,
)
from src.got.indicators import calculate_all_indicators, clip

logger = logging.getLogger(__name__)


# Node 1 盘中 T-0 未收盘日线量价口径策略
INTRADAY_BAR_POLICY_ENV = "GOT_NODE1_INTRADAY_BAR_POLICY"
INTRADAY_BAR_POLICIES = ("exclude", "scale", "keep")
DEFAULT_INTRADAY_BAR_POLICY = "exclude"
DEFAULT_INTRADAY_VOLUME_SCALE = 0.75

_SHANGHAI_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")
_MARKET_OPEN = time(9, 30)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_OPEN = time(13, 0)
_MARKET_CLOSE = time(15, 0)
# 上午成交通常更集中；权重校准使 13:30 对应 0.75 的日内成交量进度
_MORNING_SESSION_WEIGHT = 2.0 / 3.0
_AFTERNOON_SESSION_WEIGHT = 1.0 / 3.0


def _now_shanghai() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _to_shanghai_datetime(value: datetime) -> datetime:
    """将 datetime 转为上海时区；naive 输入按上海本地时间解释。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=_SHANGHAI_TZ)
    return value.astimezone(_SHANGHAI_TZ)


def _normalize_as_of_date(as_of: Optional[date]) -> Optional[date]:
    if as_of is None:
        return None
    if isinstance(as_of, datetime):
        return as_of.date()
    return as_of


def get_node1_intraday_bar_policy() -> str:
    """读取 GOT_NODE1_INTRADAY_BAR_POLICY；缺省/非法值回退 exclude。"""
    raw = os.environ.get(INTRADAY_BAR_POLICY_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_INTRADAY_BAR_POLICY
    value = raw.strip().lower()
    if value in INTRADAY_BAR_POLICIES:
        return value
    logger.warning(
        f"[Node 1] 未知 {INTRADAY_BAR_POLICY_ENV}={raw!r}，回退为 {DEFAULT_INTRADAY_BAR_POLICY}"
    )
    return DEFAULT_INTRADAY_BAR_POLICY


def _minutes_since(t: time, start_hour: int, start_minute: int) -> float:
    current = t.hour * 60 + t.minute + t.second / 60.0 + t.microsecond / 60_000_000.0
    return current - (start_hour * 60 + start_minute)


def _trading_session_progress(now: Optional[datetime] = None) -> float:
    """A 股交易时段进度（0~1），13:30 → 0.75。

    now 缺失时返回确定性默认值 0.75。
    """
    if now is None:
        return DEFAULT_INTRADAY_VOLUME_SCALE
    t = _to_shanghai_datetime(now).time()
    if t < _MARKET_OPEN:
        return 0.0
    if t <= _MORNING_CLOSE:
        return (_minutes_since(t, 9, 30) / 120.0) * _MORNING_SESSION_WEIGHT
    if t < _AFTERNOON_OPEN:
        return _MORNING_SESSION_WEIGHT
    if t <= _MARKET_CLOSE:
        return _MORNING_SESSION_WEIGHT + (
            _minutes_since(t, 13, 0) / 120.0
        ) * _AFTERNOON_SESSION_WEIGHT
    return 1.0


def _resolve_t0_bar_complete(
    as_of: Optional[date] = None,
    bar_complete: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> bool:
    """解析 T-0 日线是否已收盘。

    - 显式 bar_complete 优先。
    - 否则仅当 as_of 为今天且上海本地时间早于 15:00 时视为未收盘；
      过去日期一律视为已收盘。
    """
    if bar_complete is not None:
        return bool(bar_complete)
    now_sh = _to_shanghai_datetime(now) if now is not None else _now_shanghai()
    today = now_sh.date()
    business_date = _normalize_as_of_date(as_of) or today
    if business_date != today:
        return True
    return now_sh.time() >= _MARKET_CLOSE


def _get_last_bar_date(df: Optional[pd.DataFrame]) -> Optional[date]:
    if df is None or len(df) == 0 or "date" not in df.columns:
        return None
    raw = df["date"].iloc[-1]
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        ts = pd.to_datetime(raw, errors="coerce")
    except (TypeError, ValueError):
        return None
    if pd.isna(ts):
        return None
    return ts.date()


def _is_t0_bar_incomplete(
    df: Optional[pd.DataFrame],
    as_of: Optional[date] = None,
    bar_complete: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> bool:
    """最后一根 K 线是否为业务日 T-0 且尚未收盘。"""
    now_sh = _to_shanghai_datetime(now) if now is not None else _now_shanghai()
    business_date = _normalize_as_of_date(as_of) or now_sh.date()
    if _get_last_bar_date(df) != business_date:
        return False
    return not _resolve_t0_bar_complete(business_date, bar_complete, now_sh)


def _resolve_intraday_volume_price_settings(
    df: Optional[pd.DataFrame],
    *,
    business_as_of: date,
    t0_bar_complete: bool,
    policy: str,
    now: Optional[datetime] = None,
) -> Tuple[bool, Optional[float]]:
    """返回 (exclude_last_bar, last_bar_volume_scale) 供量价指标使用。"""
    if policy == "keep" or t0_bar_complete:
        return False, None
    if _get_last_bar_date(df) != business_as_of:
        return False, None
    if policy == "exclude":
        return True, None
    if policy == "scale":
        scale = _trading_session_progress(now)
        if scale <= 0:
            scale = 0.05
        return False, scale
    return False, None


# 指数配置
INDEX_CONFIG = {
    "tech_growth": {
        "indices": ["399006.SZ", "000688.SH"],  # 创业板指 + 科创50
        "weights": {"chinext": 0.6, "star50": 0.4},
        "aggregation": "weighted_average_with_consistency",
    },
    "mid_small_cap": {
        "indices": ["000905.SH"],  # 中证500
        "aggregation": "single",
    },
    "large_cap": {
        "indices": ["000300.SH"],  # 沪深300
        "aggregation": "single",
    },
    "display": {
        "indices": ["000001.SH"],  # 上证指数（纯展示）
        "aggregation": "none",
    },
}


class MarketAnalysisNode:
    """大盘分析节点"""

    def __init__(self, use_mock: bool = True, got_runtime=None):
        self.use_mock = use_mock
        self.got_runtime = got_runtime
        self._fetcher = None

    def _get_fetcher(self):
        """延迟初始化 DataFetcherManager"""
        if self._fetcher is None:
            from data_provider import DataFetcherManager
            self._fetcher = DataFetcherManager()
        return self._fetcher

    async def run(
        self,
        as_of: Optional[date] = None,
        bar_complete: Optional[bool] = None,
    ) -> MarketContext:
        """执行大盘分析。

        as_of/bar_complete 用于识别业务日 T-0 未收盘日线，兼容无参调用。
        """
        if self.use_mock:
            logger.info("[Node 1] 使用 mock 数据")
            return self._mock_output()

        logger.info("[Node 1] 获取真实数据")
        return await self._run_real(as_of=as_of, bar_complete=bar_complete)

    async def _run_real(
        self,
        as_of: Optional[date] = None,
        bar_complete: Optional[bool] = None,
    ) -> MarketContext:
        """真实数据逻辑"""
        now_sh = _now_shanghai()
        business_as_of = _normalize_as_of_date(as_of) or now_sh.date()
        intraday_policy = get_node1_intraday_bar_policy()
        t0_bar_complete = _resolve_t0_bar_complete(
            business_as_of, bar_complete, now_sh
        )
        fetcher = self._get_fetcher()
        available_fields = []
        missing_fields = []
        fetch_failed_fields = []

        # Step 1: 获取指数 K 线数据
        index_data = {}
        for style, config in INDEX_CONFIG.items():
            for code in config["indices"]:
                try:
                    # 获取 250 日 K 线
                    df = self._get_index_kline(fetcher, code, days=250)
                    if df is not None and len(df) > 0:
                        index_data[code] = df
                        available_fields.append(f"kline_{code}")
                    else:
                        missing_fields.append(f"kline_{code}")
                except Exception as e:
                    logger.error(f"获取指数 {code} K线失败: {e}")
                    fetch_failed_fields.append(f"kline_{code}")

        if not index_data:
            raise RuntimeError("无法获取任何指数数据")

        # Step 2: 计算各指数技术指标（T-0 未收盘日线按策略调整量价口径）
        volume_price_settings = {}
        for code, df in index_data.items():
            volume_price_settings[code] = _resolve_intraday_volume_price_settings(
                df,
                business_as_of=business_as_of,
                t0_bar_complete=t0_bar_complete,
                policy=intraday_policy,
                now=now_sh,
            )

        indicator_results = {}
        for code, df in index_data.items():
            try:
                exclude_last_bar, last_bar_volume_scale = volume_price_settings[code]
                indicators = calculate_all_indicators(
                    df,
                    exclude_last_bar=exclude_last_bar,
                    last_bar_volume_scale=last_bar_volume_scale,
                )
                indicator_results[code] = indicators
            except Exception as e:
                logger.error(f"计算指数 {code} 指标失败: {e}")

        # Step 3: 风格组合并
        tech_growth = self._aggregate_style_group(
            "tech_growth", indicator_results, index_data,
            volume_price_settings=volume_price_settings,
        )
        mid_small_cap = self._aggregate_style_group(
            "mid_small_cap", indicator_results, index_data,
            volume_price_settings=volume_price_settings,
        )
        large_cap = self._aggregate_style_group(
            "large_cap", indicator_results, index_data,
            volume_price_settings=volume_price_settings,
        )

        # Step 4: 多时间框架 mini GOT（科技成长）— score 级矛盾检测
        timeframe_got = self._aggregate_timeframe_signals(
            tech_growth.get("signals", {}),
            tech_growth.get("regime_metadata", {}),
        )

        # Step 5: 支撑/阻力位
        key_levels = self._calculate_key_levels(index_data.get("399006.SZ"))

        # Step 6: T-0 实时涨跌幅（腾讯接口，同步 HTTP → 放到线程池避免阻塞事件循环）
        today_change = await asyncio.to_thread(self._fetch_realtime_index)

        # Step 7: 跨指数一致性 + confidence（三因素加权）
        cross_consistency, cross_pattern = self._compute_cross_index_consistency(indicator_results)
        regime_metadata = tech_growth.get("regime_metadata", {})
        confidence = self._calculate_confidence(cross_consistency, timeframe_got, regime_metadata)

        # Step 8: 仓位上限计算（依赖 cross_consistency 与 tech_growth 方向分）
        # 使用创业板指的收盘价作为价格历史（代表成长股波动率）
        price_history = index_data.get("399006.SZ", pd.Series()).get("close")
        position_details = self._calculate_position_limit_v2(
            timeframe_got,
            mid_small_cap.get("trend", "neutral"),
            large_trend=large_cap.get("trend", "neutral"),
            price_history=price_history,
            cross_index_consistency=cross_consistency,
            tech_score=tech_growth.get("score"),
        )
        position_limit = position_details["position_limit"]

        # Step 9: T-0 实时修正 confidence
        confidence = self._apply_realtime_adjustment(
            confidence, tech_growth.get("score", 0), today_change
        )

        # Step 10: 市场宽度修正（涨跌家数 vs 技术面方向）
        breadth_data, breadth_quality = self._fetch_market_breadth(fetcher)
        if breadth_data:
            confidence = self._apply_breadth_adjustment(
                confidence, tech_growth.get("score", 0), breadth_data
            )

        # Step 11: reasoning 生成（纯规则；展示型 LLM 调用已删除，2026-10-30 运行时收敛）
        reasoning = self._rule_based_reasoning(
            tech_growth, timeframe_got, cross_pattern, today_change
        )

        # Step 12: 合成市场状态条件变量（下游 Node2/Node6 主消费入口，2026-08-19 新增）
        market_state = self._build_market_state(
            tech_growth=tech_growth,
            timeframe_got=timeframe_got,
            today_change=today_change,
            position_limit=position_limit,
            position_details=position_details,
        )

        # 构建输出
        return MarketContext(
            tech_growth=tech_growth,
            market_state=market_state,
            mid_small_cap=mid_small_cap,
            large_cap=large_cap,
            position_limit=position_limit,
            confidence=confidence,
            key_levels=key_levels,
            reasoning=reasoning,
            data_quality=DataQuality(
                available_fields=available_fields + ([
                    "market_breadth"] if breadth_data else []),
                missing_fields=missing_fields + ([
                    "market_breadth"] if not breadth_data and breadth_quality == "missing" else []),
                fetch_failed_fields=fetch_failed_fields + ([
                    "market_breadth"] if breadth_quality == "failed" else []),
            ),
            today_change=today_change,
            market_breadth=breadth_data,
            cross_index_consistency=cross_consistency,
            realized_volatility=position_details.get("realized_volatility"),
            vol_adjusted_position=position_details.get("vol_adjusted_position"),
            regime_scale=position_details.get("regime_scale"),
        )

    def _build_market_state(
        self,
        tech_growth: dict,
        timeframe_got: TimeframeGOTResult,
        today_change: dict,
        position_limit: float,
        position_details: dict,
    ) -> MarketStateSignal:
        """合成市场状态条件变量（2026-08-19 新增）。

        把 Node 1 已算的散字段聚合成可传导的 attack_power（进攻强度 0~1），
        供 Node 2（板块选股强度）和 Node 6（聚合权重）直接消费。

        依据（2026-08-18 东吴金工报告 + RegimeFolio）：
        - 市场状态应作为跨股票共享的条件变量，重塑下游表示与合成
        - 预测与配置必须共享同一 regime 信号，避免处方脱节（prescription misalignment）

        attack_power 合成：
        - 动量分: tech_score (-1~1) → (score+1)/2
        - mini-GOT 分: unified_score (-1~1) → (unified_score+1)/2
        - 风险分: position_limit (0.2~1.0) → 归一化
        - 暴跌 override: 最弱指数 < -3% 时强制压低到 0.15（防守优先）
        """
        # 1. 基础攻击力：技术面 + mini-GOT 加权
        tech_score = float(tech_growth.get("score", 0) or 0)
        mini_score = getattr(timeframe_got, "unified_score", 0) or 0
        momentum_power = (min(max(tech_score, -1), 1) + 1) / 2
        mini_power = (min(max(mini_score, -1), 1) + 1) / 2
        base_power = 0.5 * momentum_power + 0.5 * mini_power

        # 2. 风险状态：position_limit 反映风险预算（越低压仓越保守）
        # A 股多头无杠杆 position_limit 范围 [0.2, 1.0]，映射到 0~1
        pos_limit = float(position_limit or 0.5)
        risk_power = min(max((pos_limit - 0.2) / 0.8, 0.0), 1.0)

        # 3. 合成攻击力（动量 50% + 风险预算 50%）
        attack_power = 0.5 * base_power + 0.5 * risk_power

        # 4. 暴跌 override：最弱指数单日 < -3% → 强制防守
        crash_override = False
        if today_change:
            worst = min(today_change.values())
            if worst < -3.0:
                crash_override = True
                attack_power = min(attack_power, 0.15)

        # 5. 风险状态分类
        vol = position_details.get("realized_volatility")
        risk_state = "normal"
        if vol is not None:
            if vol > 0.45:
                risk_state = "extreme_high"
            elif vol > 0.30:
                risk_state = "high"

        # 6. regime 分类
        trend = tech_growth.get("trend", "neutral")
        regime = "transition"
        if trend == "bullish" and attack_power > 0.6:
            regime = "bull"
        elif trend == "bearish" or (crash_override and attack_power < 0.3):
            regime = "bear"

        return MarketStateSignal(
            attack_power=round(float(min(max(attack_power, 0.0), 1.0)), 4),
            regime=regime,
            mini_got_trend=getattr(timeframe_got, "unified_trend", "neutral"),
            mini_got_score=float(getattr(timeframe_got, "unified_score", 0) or 0),
            mini_got_confidence=float(getattr(timeframe_got, "timeframe_confidence", 1.0) or 1.0),
            timeframe_consistency=(tech_growth.get("consistency") or "aligned"),
            contradiction_type=getattr(timeframe_got, "contradiction_type", None),
            risk_state=risk_state,
            realized_volatility=vol,
            crash_override=crash_override,
        )

    def _get_index_kline(self, fetcher, code: str, days: int = 250) -> Optional[pd.DataFrame]:
        """获取指数 K 线数据"""
        # 保留原始代码格式（如 399006.SZ），让 DataFetcherManager 自动处理
        # 不要在这里转换为 sz399006 格式，否则 _is_index_code() 无法识别
        try:
            # 使用 DataFetcherManager 获取日线数据
            df, source = fetcher.get_daily_data(code, days=days)
            if df is not None and len(df) > 0:
                # 标准化列名
                df = df.rename(columns={
                    "日期": "date",
                    "开盘": "open",
                    "收盘": "close",
                    "最高": "high",
                    "最低": "low",
                    "成交量": "volume",
                })
                return df
        except Exception as e:
            logger.warning(f"获取指数 {code} 失败: {e}")

        return None

    def _aggregate_style_group(
        self,
        style: str,
        indicator_results: dict,
        index_data: dict,
        volume_price_settings: Optional[dict] = None,
    ) -> dict:
        """风格组合并：加权平均 + 一致性折扣"""
        config = INDEX_CONFIG[style]
        indices = config["indices"]
        aggregation = config.get("aggregation", "single")

        if aggregation == "none":
            # 纯展示
            return {"trend": "display", "score": 0.0}

        scores = []
        for code in indices:
            if code in indicator_results:
                scores.append(indicator_results[code]["weighted_score"])

        if not scores:
            return {
                "trend": "neutral",
                "score": 0.0,
                "signals": TimeframeSignals(
                    short_term=Signal(trend="neutral", score=0.0),
                    medium_term=Signal(trend="neutral", score=0.0),
                    long_term=Signal(trend="neutral", score=0.0),
                ),
                "timeframe_got": TimeframeGOTResult(
                    unified_trend="neutral",
                    unified_score=0.0,
                    timeframe_confidence=0.5,
                ),
                "regime_metadata": RegimeMetadata(
                    adx_value=25.0,
                    regime="mild_trending",
                    volatility_regime="normal",
                ),
            }

        if aggregation == "weighted_average_with_consistency":
            weights = config.get("weights", {})
            weight_values = list(weights.values())
            weighted_scores = [s * w for s, w in zip(scores, weight_values)]
            base_score = sum(weighted_scores) / sum(weight_values)

            # 一致性检测
            signs = [1 if s > 0.1 else (-1 if s < -0.1 else 0) for s in scores]
            same_direction = all(s == signs[0] for s in signs) and signs[0] != 0
            consistency_discount = 1.0 if same_direction else 0.7
            final_score = base_score * consistency_discount
            consistency_label = "aligned" if same_direction else "divergent"
        else:
            final_score = scores[0]
            consistency_label = "single"

        # 趋势判断（阈值 ±0.3，收窄自 ±0.5 以提高区分度）
        if final_score > 0.3:
            trend = "bullish"
        elif final_score < -0.3:
            trend = "bearish"
        else:
            trend = "neutral"

        # 获取第一个指数的指标详情
        first_code = indices[0]
        indicators = indicator_results.get(first_code, {})

        # 多时间框架信号：用不同 lookback 独立计算
        first_df = index_data.get(first_code)
        if first_df is not None:
            exclude_last_bar, last_bar_volume_scale = (
                volume_price_settings or {}
            ).get(first_code, (False, None))
            signals = self._calculate_timeframe_signals(
                first_df,
                exclude_last_bar=exclude_last_bar,
                last_bar_volume_scale=last_bar_volume_scale,
            )
        else:
            signals = TimeframeSignals(
                short_term=Signal(trend="neutral", score=0.0),
                medium_term=Signal(trend="neutral", score=0.0),
                long_term=Signal(trend="neutral", score=0.0),
            )

        return {
            "trend": trend,
            "score": final_score,
            "constituents": {code: indicator_results.get(code, {}).get("weighted_score", 0.0) for code in indices},
            "consistency": consistency_label,
            "signals": signals,
            "timeframe_got": self._aggregate_timeframe_signals(
                signals,
                indicators.get("regime_metadata", {}),
            ),
            "regime_metadata": RegimeMetadata(
                adx_value=indicators.get("adx_value", 25.0),
                regime=indicators.get("regime", "mild_trending"),
                volatility_regime=indicators.get("volatility_regime", "normal"),
                weights_used=indicators.get("weights_used", {}),
            ),
        }

    def _calculate_timeframe_signals(
        self,
        df: pd.DataFrame,
        *,
        exclude_last_bar: bool = False,
        last_bar_volume_scale: Optional[float] = None,
    ) -> TimeframeSignals:
        """计算多时间框架信号：用完整数据，不同框架用不同参数敏感度"""
        from src.got.indicators import (
            calculate_ma_alignment_score,
            calculate_macd_score,
            calculate_volume_price_score,
            calculate_bollinger_score,
            clip,
        )

        def _score_timeframe(df: pd.DataFrame, ma_periods: list, recent_days: int) -> float:
            """用指定参数计算单框架评分"""
            # MA 排列：用不同周期
            ma_score = calculate_ma_alignment_score(df, periods=ma_periods)

            # MACD：用完整数据计算（参数不变，但观察近期柱状图趋势）
            macd_score = calculate_macd_score(df)

            # 量价：用不同 recent_days 观察近期行为
            volume_price_score = calculate_volume_price_score(
                df,
                lookback=recent_days,
                exclude_last_bar=exclude_last_bar,
                last_bar_volume_scale=last_bar_volume_scale,
            )

            # 布林带：用完整数据
            bollinger_score = calculate_bollinger_score(df)

            # 等权加权（市场宽度暂缺）
            return (
                ma_score * 0.30 +
                macd_score * 0.30 +
                volume_price_score * 0.25 +
                bollinger_score * 0.15
            )

        short_score = _score_timeframe(df, ma_periods=[5, 10, 20], recent_days=5)
        medium_score = _score_timeframe(df, ma_periods=[5, 10, 20, 60], recent_days=20)
        long_score = _score_timeframe(df, ma_periods=[10, 20, 60, 120, 250], recent_days=60)

        return TimeframeSignals(
            short_term=Signal(trend=self._score_to_trend(short_score), score=clip(short_score, -1.0, 1.0)),
            medium_term=Signal(trend=self._score_to_trend(medium_score), score=clip(medium_score, -1.0, 1.0)),
            long_term=Signal(trend=self._score_to_trend(long_score), score=clip(long_score, -1.0, 1.0)),
        )

    def _aggregate_timeframe_signals(self, signals: TimeframeSignals, regime_metadata: dict) -> TimeframeGOTResult:
        """时间框架 mini GOT：score 级矛盾检测 + 模式分类

        改进点（相比旧版 categorical 比较）：
        - 检测 score 幅度差异而非 trend 字符串差异
        - 检测短-中冗余（信息量低）
        - 分类矛盾模式（pullback_in_uptrend / rally_in_downtrend 等）
        """
        short = signals.short_term
        medium = signals.medium_term
        long_ = signals.long_term

        # ── Score 级矛盾检测 ──
        contradictions = []

        # 短-长背离：幅度差 > 0.3 → 显著背离
        sl_gap = abs(short.score - long_.score)
        if sl_gap > 0.3:
            contradictions.append("short_vs_long")

        # 短-中冗余：幅度差 < 0.05 → 高度冗余（信息量低）
        sm_gap = abs(short.score - medium.score)
        if sm_gap < 0.05 and short.score != 0:
            contradictions.append("short_medium_redundant")

        # ── 矛盾模式分类 ──
        pattern = self._classify_timeframe_pattern(short, medium, long_)

        # ── 加权聚合（保留原权重）──
        unified_score = short.score * 0.20 + medium.score * 0.35 + long_.score * 0.45

        # ── 置信度折扣（基于矛盾模式）──
        if not contradictions:
            tf_confidence = 1.0
        elif pattern in ("pullback_in_downtrend", "rally_in_downtrend"):
            tf_confidence = 0.6  # 下跌中的反弹/回调 → 低置信
        elif pattern == "pullback_in_uptrend":
            tf_confidence = 0.85  # 上涨中的回调 → 较高置信（正常）
        elif pattern in ("broad_decline", "broad_advance"):
            tf_confidence = 1.0  # 全框架一致 → 高置信
        else:
            tf_confidence = 0.7  # 其他矛盾

        return TimeframeGOTResult(
            unified_trend=self._score_to_trend(unified_score),
            unified_score=unified_score,
            contradiction_type=pattern,
            timeframe_confidence=tf_confidence,
            llm_reasoning=None,  # LLM reasoning 在 Node 1 顶层统一生成
        )

    def _classify_timeframe_pattern(self, short, medium, long_) -> str:
        """分类时间框架矛盾模式"""
        s_sign = 1 if short.score > 0.1 else (-1 if short.score < -0.1 else 0)
        m_sign = 1 if medium.score > 0.1 else (-1 if medium.score < -0.1 else 0)
        l_sign = 1 if long_.score > 0.1 else (-1 if long_.score < -0.1 else 0)

        if s_sign == -1 and l_sign >= 0:
            return "pullback_in_uptrend"       # 短空长中/多 → 上涨回调
        elif s_sign == 1 and l_sign <= 0:
            return "rally_in_downtrend"        # 短多长空 → 下跌反弹
        elif s_sign == -1 and m_sign == -1 and l_sign == -1:
            return "broad_decline"             # 全框架空头 → 全面下跌
        elif s_sign == 1 and m_sign == 1 and l_sign == 1:
            return "broad_advance"             # 全框架多头 → 全面上涨
        elif abs(short.score - medium.score) < 0.05:
            return "short_medium_redundant"    # 短中期高度冗余
        else:
            return "mixed_signals"             # 混合信号

    def _score_to_trend(self, score: float) -> str:
        """score → trend 映射（阈值 ±0.3）"""
        if score > 0.3:
            return "bullish"
        elif score < -0.3:
            return "bearish"
        else:
            return "neutral"

    def _estimate_realized_volatility(self, price_series: pd.Series, lookback_days: int = 20) -> float:
        """
        估计实现波动率（年化）

        参考：Moreira & Muir (2017), "The Impact of Volatility Targeting"

        Args:
            price_series: 价格序列（收盘价）
            lookback_days: 回溯窗口（默认 20 日）

        Returns:
            realized_vol: 年化波动率（0.0 ~ 1.0+）
        """
        if price_series is None or len(price_series) < lookback_days:
            return 0.15  # 默认 15% 波动率

        # 计算对数收益率
        log_returns = np.log(price_series / price_series.shift(1)).dropna()

        if len(log_returns) < lookback_days:
            return 0.15

        # 最近 N 日的标准差 × √252 = 年化波动率
        recent_vol = log_returns.iloc[-lookback_days:].std()
        annualized_vol = recent_vol * np.sqrt(252)

        return max(0.05, annualized_vol)  # 最低 5%

    def _estimate_long_run_volatility(
        self,
        price_series: Optional[pd.Series],
        lookback_days: int = 20,
        min_history: int = 40,
        default_vol: float = 0.30,
    ) -> float:
        """估计长期基准波动率（严格因果：仅使用当日前历史滚动波动率的中位数）。

        避免照搬美股 15% 固定目标波动率导致 A 股成长指数长期贴死地板。
        数据长度不足时回退至 A 股成长风格常态波动率 30%。
        """
        if price_series is None or len(price_series) < min_history:
            return default_vol

        log_returns = np.log(price_series / price_series.shift(1)).dropna()
        # 严格排除最新一日，避免前视/自含偏差
        prior_returns = log_returns.iloc[:-1]
        if len(prior_returns) < lookback_days + 5:
            return default_vol

        rolling_vol = prior_returns.rolling(lookback_days).std().dropna() * np.sqrt(252)
        if len(rolling_vol) == 0:
            return default_vol

        median_vol = float(rolling_vol.median())
        if not np.isfinite(median_vol) or median_vol <= 0:
            return default_vol
        return max(0.10, median_vol)

    def _calculate_volatility_adjusted_position(
        self,
        realized_vol: float,
        target_vol: Optional[float] = None,
        short_weight: float = 0.70,
    ) -> float:
        """相对波动率缩放（短长期 70/30 混合，无杠杆多头口径）。

        核心思想：将短期实现波动率与标的自身长期中位波动率混合（Carver / Menaldo 70/30），
        常态下锚定 1.0x，仅在波动率显著高于自身常态时温和压缩（下限 0.65x，上限 1.20x），
        避免牛市放量上涨时因波动率抬升被压死在 0.5x 地板。

        Args:
            realized_vol: 短期实现波动率（年化）
            target_vol: 长期基准波动率（缺省 0.30）
            short_weight: 短期波动率混合权重（默认 0.70）

        Returns:
            position_scale: 0.65 ~ 1.20
        """
        if realized_vol <= 0:
            return 1.0

        anchor_vol = float(target_vol) if (target_vol is not None and target_vol > 0) else 0.30
        blended_vol = short_weight * realized_vol + (1.0 - short_weight) * anchor_vol
        if blended_vol <= 0:
            return 1.0

        scale = anchor_vol / blended_vol
        return clip(scale, 0.65, 1.20)

    def _calculate_regime_scaling(
        self,
        timeframe_got: TimeframeGOTResult,
        cross_index_consistency: float,
        tech_score: Optional[float] = None,
    ) -> float:
        """有方向的状态感知缩放（修复无方向一致性在 broad_decline 时反向抬仓的问题）。

        机制：
        - 以方向分（tech_score 与 timeframe unified_score 均值）为主轴；
        - 一致性（时间框架置信度 + 跨指数一致性）只用于放大当前方向的强弱：
          多头高一致 → 抬高仓位；中性/分化 → 保持中性基准 0.60；空头高一致 → 压低至 0.25~0.35。

        Args:
            timeframe_got: 时间框架 GOT 结果
            cross_index_consistency: 跨指数一致性（0 ~ 1）
            tech_score: 科技成长综合技术分（-1 ~ 1，缺省回退 unified_score）

        Returns:
            regime_scale: 0.25 ~ 0.95
        """
        tf_factor = clip(float(timeframe_got.timeframe_confidence), 0.0, 1.0)
        cross_factor = clip(float(cross_index_consistency), 0.0, 1.0)
        tf_score = clip(float(timeframe_got.unified_score), -1.0, 1.0)
        if tech_score is None:
            direction = tf_score
        else:
            direction = 0.5 * clip(float(tech_score), -1.0, 1.0) + 0.5 * tf_score

        consensus = 0.5 * tf_factor + 0.5 * cross_factor
        signed_strength = direction * (0.5 + 0.5 * consensus)
        regime_scale = 0.60 + 0.45 * signed_strength

        return clip(regime_scale, 0.25, 0.95)

    def _calculate_position_limit_v2(
        self,
        timeframe_got: TimeframeGOTResult,
        mid_trend: str,
        large_trend: str,
        price_history: Optional[pd.Series] = None,
        cross_index_consistency: float = 0.5,
        tech_score: Optional[float] = None,
    ) -> dict:
        """新版仓位上限：两层决策系统（680 日全周期样本外滚动标定）。

        Layer 1: 相对波动率调整（70/30 短长期混合，基准为历史滚动波动率中位数）
        Layer 2: 有方向的状态感知缩放（方向为主轴，一致性放大符号）

        Args:
            timeframe_got: 时间框架 GOT 结果
            mid_trend: 中期趋势（未使用，保留兼容性）
            large_trend: 长期趋势（未使用，保留兼容性）
            price_history: 价格历史（用于短期与长期波动率估计）
            cross_index_consistency: 跨指数一致性
            tech_score: 科技成长综合技术分（可选）

        Returns:
            dict: {position_limit, realized_volatility, long_run_volatility,
                   vol_adjusted_position, regime_scale}
        """
        # Layer 1: 相对波动率调整（严格因果长期中位数锚定）
        realized_vol = self._estimate_realized_volatility(price_history)
        long_run_vol = self._estimate_long_run_volatility(price_history)
        vol_adjusted = self._calculate_volatility_adjusted_position(
            realized_vol,
            target_vol=long_run_vol,
        )

        # Layer 2: 有方向的状态感知缩放
        regime_scale = self._calculate_regime_scaling(
            timeframe_got,
            cross_index_consistency,
            tech_score=tech_score,
        )

        # 基础仓位 = 相对波动率调整 × 有向状态缩放（多头无杠杆限制在 0.20 ~ 1.00）
        position_limit = clip(vol_adjusted * regime_scale, 0.20, 1.00)

        return {
            "position_limit": position_limit,
            "realized_volatility": realized_vol,
            "long_run_volatility": long_run_vol,
            "vol_adjusted_position": vol_adjusted,
            "regime_scale": regime_scale,
        }

    def _calculate_key_levels(self, df: Optional[pd.DataFrame]) -> KeyLevels:
        """计算支撑/阻力位"""
        if df is None or len(df) < 20:
            return KeyLevels()

        close = df['close']
        high = df['high']
        low = df['low']

        # 短期（20日）
        short_support = max(close.rolling(20).mean().iloc[-1], low.tail(20).min())
        short_resistance = max(high.tail(20).max(), close.rolling(20).mean().iloc[-1] * 1.05)

        # 中期（60日）
        mid_support = min(close.rolling(60).mean().iloc[-1] if len(df) >= 60 else close.min(), low.tail(60).min())
        mid_resistance = high.tail(60).max() if len(df) >= 60 else high.max()

        return KeyLevels(
            short_term={"support": short_support, "resistance": short_resistance},
            mid_term={"support": mid_support, "resistance": mid_resistance},
        )

    def _calculate_confidence(
        self,
        cross_index_consistency: float,
        timeframe_got: TimeframeGOTResult,
        regime_metadata: dict,
    ) -> float:
        """置信度 = 三因素加权（替代旧版 |score| 语义）

        1. 跨指数一致性（35%）: 5 个指数同向 → 1.0, 分化 → 低
        2. 跨时间框架一致性（35%）: timeframe_got.timeframe_confidence
        3. ADX 趋势强度（30%）: ADX ≥ 40 → 1.0, ADX=0 → 0.0
        """
        tf_conf = timeframe_got.timeframe_confidence

        adx = regime_metadata.get("adx_value", 25.0) if isinstance(regime_metadata, dict) else getattr(regime_metadata, "adx_value", 25.0)
        adx_factor = min(adx / 40.0, 1.0)

        confidence = (cross_index_consistency * 0.35 +
                      tf_conf * 0.35 +
                      adx_factor * 0.30)

        return clip(confidence, 0.05, 1.0)

    def _compute_cross_index_consistency(self, indicator_results: dict) -> tuple[float, str]:
        """5 个指数的方向一致性（替代 market_breadth 的"参与度"功能）

        Returns:
            (consistency_score, pattern)
            consistency_score: 0~1, 1=全部同向
            pattern: broad_advance / broad_decline / growth_lead / value_lead / divergent
        """
        scores = {}
        for code, r in indicator_results.items():
            ws = r.get("weighted_score", 0.0)
            if ws is not None:
                scores[code] = ws

        if not scores:
            return 0.0, "divergent"

        directions = {code: (1 if s > 0.1 else (-1 if s < -0.1 else 0))
                      for code, s in scores.items()}

        pos = sum(1 for d in directions.values() if d > 0)
        neg = sum(1 for d in directions.values() if d < 0)
        total = len(directions)

        consistency = abs(pos - neg) / total if total > 0 else 0

        # 分类模式
        tech_codes = {"399006.SZ", "000688.SH"}
        value_codes = {"000300.SH", "000001.SH"}
        tech_avg = sum(scores.get(c, 0) for c in tech_codes if c in scores) / max(len(tech_codes), 1)
        value_avg = sum(scores.get(c, 0) for c in value_codes if c in scores) / max(len(value_codes), 1)

        if pos == total and pos > 0:
            pattern = "broad_advance"
        elif neg == total and neg > 0:
            pattern = "broad_decline"
        elif tech_avg > 0.1 and value_avg < -0.1:
            pattern = "growth_lead"
        elif value_avg > 0.1 and tech_avg < -0.1:
            pattern = "value_lead"
        else:
            pattern = "divergent"

        return clip(consistency, 0, 1), pattern

    def _apply_realtime_adjustment(self, confidence: float, signal_score: float, today_change: dict) -> float:
        """T-0 实时涨跌幅修正置信度（Fix 4）

        技术信号方向 vs 今日实际方向不一致 → 降低 confidence
        同向 → 微增 confidence
        """
        if not today_change:
            return confidence

        tech_direction = 1 if signal_score > 0 else (-1 if signal_score < 0 else 0)
        today_values = list(today_change.values())
        today_avg = sum(today_values) / len(today_values) if today_values else 0
        today_direction = 1 if today_avg > 0.5 else (-1 if today_avg < -0.5 else 0)

        if tech_direction != 0 and today_direction != 0 and tech_direction != today_direction:
            # 技术面信号与今日实际反向 → 降低 confidence
            adjusted = confidence * 0.7
            logger.info(
                f"[Node 1] T-0 修正: 技术面={'多' if tech_direction > 0 else '空'} "
                f"vs 今日={today_avg:+.2f}% → confidence {confidence:.2f} → {adjusted:.2f}"
            )
            return adjusted
        elif tech_direction != 0 and today_direction == tech_direction:
            # 同向 → 微增
            return min(confidence * 1.1, 1.0)

        return confidence

    

    @staticmethod
    def _rule_based_reasoning(
        tech_growth: dict,
        timeframe_got: TimeframeGOTResult,
        cross_pattern: str,
        today_change: dict,
    ) -> str:
        """规则拼接降级方案"""
        tg_trend = tech_growth.get("trend", "neutral") if isinstance(tech_growth, dict) else "neutral"
        tg_score = tech_growth.get("score", 0) if isinstance(tech_growth, dict) else 0

        parts = [f"科技成长{tg_trend}(score={tg_score:+.2f})"]
        parts.append(f"跨指数: {cross_pattern}")
        parts.append(f"时间框架: {timeframe_got.contradiction_type}")

        if today_change:
            sh = today_change.get("sh")
            if sh is not None:
                parts.append(f"今日上证{sh:+.2f}%")

        return "，".join(parts) + "。"

    def _fetch_realtime_index(self) -> dict:
        """用腾讯接口获取三大指数 T-0 实时涨跌幅。

        Returns:
            {"sh": -1.08, "sz": -1.43, "cy": -1.38} 或空 dict（获取失败时）
        """
        import urllib.request

        url = "https://qt.gtimg.cn/q=sh000001,sz399001,sz399006"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            resp = urllib.request.urlopen(req, timeout=10)
            data = resp.read().decode("gbk")
            result = {}
            # 腾讯接口返回格式: v_sh000001="1~上证指数~000001~3835.06~..."
            # 字段[3]=最新价, 字段[4]=昨收, 字段[32]=涨跌幅
            for line in data.strip().split(";"):
                if "=" not in line:
                    continue
                var_name = line.split("=")[0].strip()
                parts = line.split("~")
                if len(parts) < 33:
                    continue
                try:
                    pct = float(parts[32])
                except (ValueError, IndexError):
                    continue
                if "sh000001" in var_name:
                    result["sh"] = pct
                elif "sz399001" in var_name:
                    result["sz"] = pct
                elif "sz399006" in var_name:
                    result["cy"] = pct
            if result:
                logger.info(f"[Node 1] T-0 实时指数: {result}")
            return result
        except Exception as exc:
            logger.warning(f"[Node 1] T-0 实时指数获取失败: {exc}")
            return {}

    def _fetch_market_breadth(self, fetcher) -> Tuple[Optional[Dict], str]:
        """获取市场宽度（涨跌家数）。

        Returns:
            (breadth_data, quality): quality = "normal" / "missing" / "failed"
        """
        try:
            breadth = fetcher.get_market_breadth()
            if breadth:
                logger.info(f"[Node 1] 市场宽度: 上涨{breadth.get('up_count', 0)}家, "
                            f"下跌{breadth.get('down_count', 0)}家")
                return breadth, "normal"
            return None, "missing"
        except Exception as exc:
            logger.warning(f"[Node 1] 市场宽度获取失败: {exc}")
            return None, "failed"

    def _apply_breadth_adjustment(
        self, confidence: float, tech_score: float, breadth: Dict
    ) -> float:
        """市场宽度与技术面方向不一致时，降低 confidence。

        逻辑：
        - 技术面看空 (score < -0.3) 但红盘占优 (up > down) → confidence *= 0.7
        - 技术面看多 (score > 0.3) 但绿盘占优 (up < down) → confidence *= 0.7
        - 方向一致 → 不调整
        """
        up_count = breadth.get("up_count", 0)
        down_count = breadth.get("down_count", 0)

        if up_count == 0 and down_count == 0:
            return confidence

        breadth_bullish = up_count > down_count
        tech_bearish = tech_score < -0.3
        tech_bullish = tech_score > 0.3

        # 方向不一致时降低 confidence
        if (tech_bearish and breadth_bullish) or (tech_bullish and not breadth_bullish):
            adjusted = confidence * 0.7
            logger.info(f"[Node 1] 市场宽度修正: tech_score={tech_score:.2f}, "
                        f"up/down={up_count}/{down_count}, confidence {confidence:.2f} → {adjusted:.2f}")
            return adjusted

        return confidence

    def _mock_output(self) -> MarketContext:
        """Mock 输出（震荡偏空场景）"""
        # ... (保留原有 mock 实现)
        tech_growth = TechGrowthSignal(
            trend="neutral",
            score=-0.15,
            constituents={"chinext": -0.20, "star50": -0.08},
            consistency="aligned",
            signals=TimeframeSignals(
                short_term=Signal(trend="bearish", score=-0.35),
                medium_term=Signal(trend="neutral", score=-0.10),
                long_term=Signal(trend="bullish", score=0.25),
            ),
            timeframe_got=TimeframeGOTResult(
                unified_trend="neutral",
                unified_score=-0.05,
                contradiction_type="pullback_in_uptrend",
                timeframe_confidence=0.75,
                llm_reasoning="短期回调但长期多头，属趋势内修正",
            ),
            regime_metadata=RegimeMetadata(
                adx_value=22.5,
                regime="mild_trending",
                volatility_regime="normal",
                weights_used={
                    "ma_alignment": 0.29,
                    "macd": 0.29,
                    "volume_price": 0.24,
                    "bollinger": 0.18,
                },
            ),
        )

        mid_small_cap = StyleSignal(
            trend="bearish",
            score=-0.40,
            signals=TimeframeSignals(
                short_term=Signal(trend="bearish", score=-0.50),
                medium_term=Signal(trend="bearish", score=-0.35),
                long_term=Signal(trend="neutral", score=0.05),
            ),
        )

        large_cap = StyleSignal(
            trend="neutral",
            score=0.10,
            signals=TimeframeSignals(
                short_term=Signal(trend="neutral", score=0.05),
                medium_term=Signal(trend="neutral", score=0.15),
                long_term=Signal(trend="bullish", score=0.30),
            ),
        )

        position_limit = 0.5 * 0.75 * 0.5  # = 0.1875

        return MarketContext(
            tech_growth=tech_growth,
            market_state=MarketStateSignal(
                attack_power=0.45,
                regime="transition",
                mini_got_trend="neutral",
                mini_got_score=0.10,
                mini_got_confidence=0.8,
                crash_override=False,
            ),
            mid_small_cap=mid_small_cap,
            large_cap=large_cap,
            position_limit=round(position_limit, 2),
            confidence=0.65,
            key_levels=KeyLevels(
                short_term={"support": 3180.0, "resistance": 3280.0},
                mid_term={"support": 3100.0, "resistance": 3350.0},
                volume_profile={"poc": 3220.0, "value_area_low": 3180.0, "value_area_high": 3260.0},
            ),
            reasoning="[Mock] 短期偏弱但长期多头格局未破，中小盘承压明显。建议控制仓位。",
            data_quality=DataQuality(
                available_fields=["index_kline", "volume", "ma", "macd"],
                missing_fields=[],
            ),
        )
