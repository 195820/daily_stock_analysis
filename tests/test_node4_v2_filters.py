# -*- coding: utf-8 -*-
"""Node 4 v2.0 前置去噪 / 去重单测（4.1）。

覆盖 12-18 常见样本形态：
- 盘前/早盘/午评/收评/盘前要闻一览/涨停分析/纯期货涨跌播报被拦截；
- 纯海外临床/技术突破电报、Anthropic 融资、Moderna II 期、美联储/CPI/PPI/非农等
  宏观事实完整放行；
- bucket_input 前置过滤 + 同方向标题聚类去重（不跨方向误合并、不修改入参）。
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.got.node4.lexicon import (
    is_commodity_price_digest_title,
    is_macro_digest_title,
)
from src.got.node4.pipeline import _prefilter_bucket_input


class MacroDigestFilterTest(unittest.TestCase):
    def test_market_digest_titles_are_blocked(self) -> None:
        samples = [
            "盘前大涨：三大指数齐升",
            "早盘高开：沪指涨0.5%",
            "早盘高走，创业板指领涨",
            "早盘要闻：隔夜市场汇总",
            "盘前要闻一览：今日关注",
            "午评：A股半日震荡",
            "收评：两市成交额放大",
            "涨停分析：今日强势股梳理",
            "涨停复盘：连板梯队一览",
            "投资避雷针：今日风险提示",
            "股市午报：板块轮动",
            "14点快评：指数冲高回落",
            "美股收评：科技股走强",
            "美股收盘：三大指数涨跌不一",
            "关于对问询函回复的公告",
        ]
        for title in samples:
            self.assertTrue(is_macro_digest_title(title), title)

    def test_factual_macro_and_overseas_events_are_allowed(self) -> None:
        samples = [
            "Moderna宣布mRNA癌症疫苗II期临床达到主要终点",
            "纯海外临床：某药企III期试验达到主要终点",
            "Anthropic发布1亿美元生物学技术突破",
            "海外技术突破：新型电池能量密度创新高",
            "美联储宣布降息25个基点",
            "美国CPI同比上涨2.8%",
            "美国PPI环比下降0.1%",
            "非农就业新增15万人",
            "欧洲央行维持利率不变",
            "日本央行调整收益率曲线控制",
            "某公司收到交易所问询函",
        ]
        for title in samples:
            self.assertFalse(is_macro_digest_title(title), title)


class CommodityPriceDigestFilterTest(unittest.TestCase):
    def test_pure_futures_price_broadcasts_are_blocked(self) -> None:
        samples = [
            "国际油价涨超3%",
            "WTI原油收涨2%",
            "原油期货大涨",
            "布伦特原油跳水跌逾2%",
            "黄金期货收跌1.2%",
            "螺纹钢主力合约涨超2%",
            "沪铜主力合约涨超2%",
            "碳酸锂期货跌超3%",
            "伦镍收涨1.8%",
        ]
        for title in samples:
            self.assertTrue(is_commodity_price_digest_title(title), title)

    def test_commodity_substantive_events_are_allowed(self) -> None:
        samples = [
            "OPEC+宣布减产，国际油价大涨",
            "原油库存下降200万桶",
            "沙特油田遭袭击 油价飙升",
            "多国宣布出口管制 铜价上涨",
            "某公司签署原油订单",
            "原油期货新品种获批",
            "煤炭库存下降，煤价上涨",
            "美联储宣布降息25个基点",
            "Moderna宣布mRNA癌症疫苗II期临床达到主要终点",
            "高速铜缆连接技术突破，行业关注度大涨",
            "固态锂电池量产提速，续航暴涨",
            "铝镁合金人形机器人外壳首发，市场看涨",
        ]
        for title in samples:
            self.assertFalse(is_commodity_price_digest_title(title), title)


class PrefilterBucketInputTest(unittest.TestCase):
    def test_filters_noise_and_dedupes_within_direction_only(self) -> None:
        original = [
            {"id": "1", "title": "盘前大涨：三大指数齐升", "source": "cls"},
            {"id": "2", "title": "国际油价涨超3%", "source": "cls"},
            {"id": "3", "title": "热榜噪声", "source": "ths_hot"},
            {
                "id": "4",
                "title": "公司中标10亿元储能项目",
                "source": "cls",
                "direction": "positive",
            },
            {
                "id": "5",
                "title": "公司中标10亿元储能项目",
                "source": "sina",
                "direction": "positive",
                "url": "https://example.com/5",
            },
            {
                "id": "6",
                "title": "公司中标10亿元储能项目",
                "source": "eastmoney",
                "direction": "negative",
            },
            {
                "id": "7",
                "title": "公司中标10亿元储能项目落地",
                "source": "sina",
                "direction": "positive",
            },
            {"id": "8", "title": "美联储宣布降息25个基点", "source": "sina"},
        ]
        snapshot = [dict(item) for item in original]

        result = _prefilter_bucket_input(original)

        # 不修改入参对象。
        self.assertEqual(original, snapshot)
        titles = [item["title"] for item in result]
        self.assertEqual(
            titles,
            [
                "公司中标10亿元储能项目",
                "公司中标10亿元储能项目",
                "美联储宣布降息25个基点",
            ],
        )
        ids = [item["id"] for item in result]
        # 同方向 cluster 保留字段更完整的 5（带 url），不同方向 6 不合并保留。
        self.assertIn("5", ids)
        self.assertNotIn("4", ids)
        self.assertIn("6", ids)
        self.assertNotIn("7", ids)

    def test_dedup_keeps_first_when_completeness_ties(self) -> None:
        items = [
            {"id": "a", "title": "Moderna宣布mRNA癌症疫苗II期临床达到主要终点", "source": "cls"},
            {"id": "b", "title": "Moderna宣布mRNA癌症疫苗II期临床达到主要终点", "source": "sina"},
        ]
        result = _prefilter_bucket_input(items)
        self.assertEqual([item["id"] for item in result], ["a"])


if __name__ == "__main__":
    unittest.main()
