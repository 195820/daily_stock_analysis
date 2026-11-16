"""Node 2 行业板块视角（中期趋势，独立于概念板块）。"""

from __future__ import annotations

import asyncio
from src.got.schemas import DataQuality, SectorDetail
from typing import Optional
import logging
from src.got.node2.constants import _CONCURRENT_FETCHES, _KLINE_LOOKBACK_DAYS, _build_frame_group

logger = logging.getLogger(__name__)


class IndustryMixin:
    """Node 2 行业板块视角（中期趋势，独立于概念板块）。"""

    async def _fetch_and_score_industry_boards(
        self, quality: DataQuality,
    ) -> list[SectorDetail]:
        """获取行业板块 K 线 → 4 维百分位评分 → Top 10。

        独立于概念板块评分，提供中期行业风格轮动视角。
        行业板块使用 mootdx 881xxx K 线数据。
        """
        # 获取行业板块列表
        industry_boards = await asyncio.to_thread(
            self.fetcher.get_all_industry_boards,
        )
        if not industry_boards:
            logger.warning("[Node 2] 行业板块列表不可用，跳过行业视角")
            quality.missing_fields.append("industry_board_list")
            return []

        quality.available_fields.append("industry_board_list")
        logger.info(f"[Node 2] 行业板块: {len(industry_boards)} 个")

        # 并发获取 K 线（限制并发数）
        semaphore = asyncio.Semaphore(_CONCURRENT_FETCHES)
        days = _KLINE_LOOKBACK_DAYS

        async def fetch_one(board: dict) -> Optional[dict]:
            async with semaphore:
                try:
                    kline_df = await asyncio.to_thread(
                        self.fetcher.get_board_kline,
                        board["code"], "industry", days,
                    )
                    if kline_df is None or len(kline_df) < 15:
                        return None
                    board["klines"] = self._df_to_klines(kline_df, board["name"])
                    # 提取涨跌家数（mootdx K 线可能包含）
                    if len(kline_df) > 0:
                        last_row = kline_df.iloc[-1]
                        if "up_count" in last_row:
                            board["up_count"] = int(last_row.get("up_count", 0))
                        if "down_count" in last_row:
                            board["down_count"] = int(last_row.get("down_count", 0))
                    return board
                except Exception:
                    return None

        results = await asyncio.gather(*(fetch_one(b) for b in industry_boards))
        valid = [r for r in results if r is not None]
        if not valid:
            logger.warning("[Node 2] 行业板块 K 线全部获取失败")
            return []

        logger.info(f"[Node 2] 行业 K 线: {len(valid)}/{len(industry_boards)} 成功")

        # Pass 1: 原始指标
        all_raw = [self._calculate_raw_metrics(
            self._klines_to_df(b["klines"]), b,
        ) for b in valid]

        # Pass 2: 截面百分位排名（行业板块内部独立排名）
        all_ranked = self._apply_cross_sectional_ranking(all_raw)

        # 构建 SectorDetail（取 Top 10）
        scored = []
        for i, board in enumerate(valid):
            indicators = all_ranked[i]
            score = self._calc_strength_score(indicators)
            scored.append((score, board, indicators))

        scored.sort(key=lambda x: x[0], reverse=True)

        top_industries = []
        for score, board, indicators in scored[:10]:
            detail = SectorDetail(
                code=board["code"],
                name=board["name"],
                risk="normal",      # 行业板块不做相位/风险分类
                lane_hint="neutral",  # 仅描述：行业视角不进候选车道
                strength_score=round(score, 1),
                indicators=indicators,
                frame_group=board.get("frame_group", _build_frame_group(board["name"])),
            )
            top_industries.append(detail)

        return top_industries
