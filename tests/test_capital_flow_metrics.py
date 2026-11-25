# -*- coding: utf-8 -*-
"""Node 3 资金流结构指标（capital_flow_metrics）+ 选股 R2 消费口径。

覆盖本轮「流向」轴的验收点：
1. 通道聚合项（融资融券等）从所有输出剔除
2. flow_ratio / participation / per_stock / divergence / breadth 口径
3. 双版本基础分（v1 旧口径含通道无宽度 / v2 剔通道 + 资金宽度）
4. 选股 `_parse_sector_flow` 优先吃 flow_ratio，`GOT_SCREENER_CAPITAL_RATIO=0` 回滚净额
"""

import pytest
import pandas as pd

from src.got.capital_flow_metrics import compute_flow_block, is_capital_channel


def _concept_df() -> pd.DataFrame:
    return pd.DataFrame({
        "行业": ["融资融券", "芯片概念", "银行", "机器人概念"],
        "行业-涨跌幅": [1.0, 3.0, -1.0, 2.0],
        "流入资金": [100.0, 80.0, 30.0, 60.0],
        "流出资金": [50.0, 40.0, 45.0, 30.0],
        "净额": [50.0, 40.0, -15.0, 30.0],
        "公司家数": [100, 50, 40, 60],
    })


def _industry_df() -> pd.DataFrame:
    return pd.DataFrame({
        "行业": ["半导体", "保险"],
        "行业-涨跌幅": [4.0, 1.5],
        "流入资金": [50.0, 30.0],
        "流出资金": [20.0, 20.0],
        "净额": [30.0, 10.0],
        "公司家数": [30, 5],
    })


@pytest.fixture
def block() -> dict:
    result = compute_flow_block(_concept_df(), _industry_df())
    assert result is not None
    return result


# ─────────────────────────── 通道项剔除 ───────────────────────────

def test_channel_terms_excluded_from_all_outputs(block):
    assert "融资融券" not in block["sector_flow_all"]
    assert "融资融券" not in block["sector_flow_metrics"]
    assert block["channels_excluded"] == ["融资融券"]
    assert not any("融资融券" in label for label in block["top_concepts"])


def test_channel_readings_kept_in_market_flow(block):
    """通道项不进板块排名/总量，但作为「资金类型总量」保留读数。"""
    channels = block["market_flow"]["channels"]
    assert channels["融资融券"]["net"] == 50.0
    assert channels["融资融券"]["gross"] == 150.0
    assert channels["融资融券"]["companies"] == 100
    assert channels["融资融券"]["source"] == "concept"
    # 不计入板块总量 / 宽度 / 板块数
    assert block["market_flow"]["boards"] == 5
    assert block["market_flow"]["total_gross"] == pytest.approx(120 + 75 + 90 + 70 + 50)


def test_is_capital_channel_suffix_variant():
    assert is_capital_channel("融资融券")
    assert is_capital_channel("融资融券概念")
    assert is_capital_channel("北向资金")
    assert not is_capital_channel("芯片概念")
    assert not is_capital_channel("")


# ─────────────────────────── 结构指标口径 ───────────────────────────

def test_flow_ratio_participation_per_stock(block):
    row = block["sector_flow_metrics"]["芯片概念"]
    assert row["flow_ratio"] == pytest.approx(40 / 120)
    assert row["participation"] == pytest.approx(80 / 120)
    assert row["per_stock"] == 0.8
    assert row["gross"] == 120.0
    assert row["net"] == 40.0
    assert row["source"] == "concept"


def test_market_flow_breadth(block):
    market = block["market_flow"]
    assert market["boards"] == 5
    assert market["breadth"] == 0.8
    assert market["total_net"] == pytest.approx(40 - 15 + 30 + 30 + 10)
    assert market["net_to_gross"] == pytest.approx(
        market["total_net"] / market["total_gross"], abs=1e-4
    )


def test_divergence_pct_rank(block):
    """pct_rank = count(v <= x) / n：芯片资金强于价格(+0.2)，半导体价格强于资金(-0.2)。"""
    assert block["sector_flow_metrics"]["芯片概念"]["divergence"] == pytest.approx(0.2)
    assert block["sector_flow_metrics"]["半导体"]["divergence"] == pytest.approx(-0.2)


def test_score_dual_version(block):
    assert block["score_v2"] == pytest.approx(0.1896, abs=1e-3)
    assert block["score_v1"] == pytest.approx(0.1553, abs=1e-3)
    # v2 剔除融资融券(净额 50 大板块)后基础强度下降，但资金宽度 0.8 加成更多
    assert block["score_v2"] > block["score_v1"]


# ─────────────────────────── 降级路径 ───────────────────────────

def test_empty_inputs_return_none():
    assert compute_flow_block(None, None) is None
    assert compute_flow_block(pd.DataFrame(), pd.DataFrame()) is None


def test_missing_structural_columns_degrade_to_none():
    """只有名称/净额列（历史 fixture 形态）→ 结构指标为 None，breadth 仍可算。"""
    concept = pd.DataFrame({"名称": ["AI视频", "半导体", "银行"], "今日净额": [42.0, 25.5, -10.0]})
    industry = pd.DataFrame({"名称": ["种植业", "金融"], "今日净额": [1.8, -5.0]})
    result = compute_flow_block(concept, industry)
    assert result is not None
    row = result["sector_flow_metrics"]["AI视频"]
    assert row["flow_ratio"] is None
    assert row["participation"] is None
    assert row["per_stock"] is None
    assert row["divergence"] is None
    assert result["market_flow"]["breadth"] == pytest.approx(3 / 5)
    assert result["score_v2"] is not None


# ─────────────────────────── 选股侧消费 ───────────────────────────

def _ratio_capital_ctx() -> dict:
    metrics = {
        f"板块{i}": {"net": float(i), "gross": 100.0, "flow_ratio": i / 100.0}
        for i in range(12)
    }
    return {"evidence": {"sector_flow": {
        "sector_flow_metrics": metrics,
        "sector_flow_all": {f"板块{i}": float(i) * 10 for i in range(12)},
    }}}


def test_screener_prefers_flow_ratio(monkeypatch):
    from src.services.stock_screener import StockScreenerPipeline

    monkeypatch.delenv("GOT_SCREENER_CAPITAL_RATIO", raising=False)
    parsed = StockScreenerPipeline._parse_sector_flow(_ratio_capital_ctx())
    assert len(parsed) == 12
    assert parsed["板块3"] == pytest.approx(0.03)


def test_screener_ratio_rollback_env(monkeypatch):
    from src.services.stock_screener import StockScreenerPipeline

    monkeypatch.setenv("GOT_SCREENER_CAPITAL_RATIO", "0")
    parsed = StockScreenerPipeline._parse_sector_flow(_ratio_capital_ctx())
    assert parsed["板块3"] == pytest.approx(30.0)  # 回滚到绝对净额


def test_screener_falls_back_when_metrics_too_narrow(monkeypatch):
    """metrics 板块数 ≤10 → 不用 flow_ratio，仍走 sector_flow_all。"""
    from src.services.stock_screener import StockScreenerPipeline

    monkeypatch.delenv("GOT_SCREENER_CAPITAL_RATIO", raising=False)
    ctx = _ratio_capital_ctx()
    metrics = ctx["evidence"]["sector_flow"]["sector_flow_metrics"]
    for name in list(metrics)[3:]:
        del metrics[name]
    parsed, source = StockScreenerPipeline._parse_sector_flow_with_source(ctx)
    assert source == "sector_flow_all"
    assert parsed["板块3"] == pytest.approx(30.0)
