# -*- coding: utf-8 -*-
"""个股→板块成分表（board_constituents）：一次性导入 + 本地缓存 + 位置轴 rollup。

覆盖：
1. CSV（UTF-8 BOM）/ JSON 三种形状都能解析
2. 列名模糊匹配、代码归一化、类型归一化（概念/行业 → concept/industry）
3. industry 与 concept 分桶：industry 可加总，concept 标 overlapping
4. 无表 → None（不阻断 Node 3）
"""

import json

import pytest

from src.got import board_constituents as bc


def _write_csv(tmp_path, text: str, *, encoding: str = "utf-8-sig"):
    path = tmp_path / "stock_board_map.csv"
    path.write_text(text, encoding=encoding)
    return path


def test_load_csv_with_types(tmp_path):
    path = _write_csv(
        tmp_path,
        "板块名称,股票代码,股票名称,板块类型\n"
        "半导体,300308,中际旭创,行业\n"
        "芯片概念,300308,中际旭创,概念\n"
        "半导体,600519,贵州茅台,行业\n",
    )
    board_map = bc.load_board_map(path)
    assert board_map is not None
    assert board_map["meta"]["rows"] == 3
    assert board_map["meta"]["stocks"] == 2
    assert board_map["meta"]["boards"] == 2
    assert board_map["board_types"] == {"半导体": "industry", "芯片概念": "concept"}
    assert board_map["stocks"]["300308"]["industry"] == "半导体"
    assert set(board_map["stocks"]["300308"]["boards"]) == {"半导体", "芯片概念"}


def test_load_csv_without_type_column_defaults_unknown(tmp_path):
    path = _write_csv(tmp_path, "板块,代码\n白酒,600519\n")
    board_map = bc.load_board_map(path)
    assert board_map["board_types"] == {"白酒": "unknown"}
    assert board_map["stocks"]["600519"]["industry"] is None


def test_load_json_board_to_codes(tmp_path):
    path = tmp_path / "map.json"
    path.write_text(json.dumps({"半导体": ["300308", "600519"]}), encoding="utf-8")
    board_map = bc.load_board_map(path)
    assert board_map["meta"]["rows"] == 2
    assert set(board_map["stocks"]) == {"300308", "600519"}


def test_load_json_code_to_boards(tmp_path):
    path = tmp_path / "map.json"
    path.write_text(json.dumps({
        "300308": {"boards": ["芯片概念"], "industry": "半导体"},
    }), encoding="utf-8")
    board_map = bc.load_board_map(path)
    assert board_map["stocks"]["300308"]["industry"] == "半导体"
    assert "芯片概念" in board_map["stocks"]["300308"]["boards"]
    assert board_map["board_types"]["半导体"] == "industry"


def test_missing_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path / "empty")
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "nope.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    monkeypatch.setattr(bc, "TDX_BLOCK_CSV", tmp_path / "nope_tdx.csv")
    bc._CACHE.clear()
    assert bc.load_board_map() is None


def test_discovers_all_csv_in_dir(tmp_path, monkeypatch):
    """目录内多个 CSV 自动发现并合并（industry + concept 互补）。"""
    (tmp_path / "industry_em.csv").write_text(
        "板块名称,股票代码,板块类型\n半导体,300308,行业\n", encoding="utf-8")
    (tmp_path / "concept_em.csv").write_text(
        "板块名称,股票代码,板块类型\n芯片概念,300308,概念\n", encoding="utf-8")
    (tmp_path / ".progress_industry.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path)
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    bc._CACHE.clear()
    board_map = bc.load_board_map()
    assert board_map["meta"]["boards"] == 2
    assert board_map["board_types"] == {"半导体": "industry", "芯片概念": "concept"}
    assert set(board_map["stocks"]["300308"]["boards"]) == {"半导体", "芯片概念"}
    assert len(board_map["sources"]) == 2


def test_skips_non_a_codes_and_noise_boards(tmp_path, monkeypatch):
    (tmp_path / "industry_em.csv").write_text(
        "板块名称,股票代码,板块类型\n"
        "半导体,300308,行业\n"
        "半导体,900945,行业\n"      # B 股
        "半导体,880491,行业\n"      # 板块指数
        "昨日涨停,600519,概念\n",   # 噪声板
        encoding="utf-8")
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path)
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    bc._CACHE.clear()
    board_map = bc.load_board_map()
    assert board_map["meta"]["skipped_non_a"] == 2
    assert "昨日涨停" not in board_map["board_types"]
    assert set(board_map["stocks"]) == {"300308"}


def test_industry_type_wins_on_conflict(tmp_path):
    path = _write_csv(
        tmp_path,
        "板块名称,股票代码,板块类型\n"
        "半导体,300308,概念\n"
        "半导体,600519,行业\n",
    )
    board_map = bc.load_board_map(path)
    assert board_map["board_types"]["半导体"] == "industry"


# ─────────────────────────── rollup ───────────────────────────

STOCKS = {
    "300308": {"name": "中际旭创",
               "leverage": {"net": 1.0, "balance": 100.0},
               "institution": {"net": 2.0}, "hot_money": {"net": -0.5},
               "block_trade": None},
    "600519": {"name": "贵州茅台",
               "leverage": {"net": -0.2, "balance": 50.0},
               "institution": None, "hot_money": None,
               "block_trade": {"amount": 3.0}},
}


def _map():
    return {
        "path": "x.csv",
        "stocks": {
            "300308": {"boards": ["半导体", "芯片概念"], "industry": "半导体"},
            "600519": {"boards": ["半导体", "白酒"], "industry": "白酒"},
        },
        "board_types": {"半导体": "industry", "白酒": "industry", "芯片概念": "concept"},
        "meta": {"stale_days": 1.5, "stocks": 2, "boards": 3},
    }


def test_rollup_industry_is_additive():
    boards = bc.rollup_positions(STOCKS, _map())
    semi = boards["exclusive"]["半导体"]
    assert semi["type"] == "industry"
    assert semi["stocks"] == 2
    assert semi["leverage_net"] == pytest.approx(0.8)        # 1.0 + (-0.2)
    assert semi["leverage_balance"] == pytest.approx(150.0)
    assert semi["institution_net"] == pytest.approx(2.0)
    assert "overlapping" not in semi


def test_rollup_concept_marked_overlapping():
    boards = bc.rollup_positions(STOCKS, _map())
    concept = boards["overlapping"]["芯片概念"]
    assert concept["overlapping"] is True
    assert concept["leverage_net"] == pytest.approx(1.0)
    assert concept["institution_net"] == pytest.approx(2.0)


def test_rollup_coverage_and_block_trade():
    boards = bc.rollup_positions(STOCKS, _map())
    coverage = boards["coverage"]
    assert coverage["matched_stocks"] == 2
    assert coverage["total_stocks"] == 2
    assert coverage["map_stale_days"] == 1.5
    assert boards["exclusive"]["白酒"]["block_trade_amount"] == pytest.approx(3.0)


def test_rollup_without_map_returns_none():
    assert bc.rollup_positions(STOCKS, None) is None
    assert bc.rollup_positions({}, _map()) is None


def test_rollup_ignores_unmapped_stocks():
    stocks = dict(STOCKS)
    stocks["000001"] = {"name": "平安银行", "leverage": {"net": 9.0, "balance": 999.0},
                        "institution": None, "hot_money": None, "block_trade": None}
    boards = bc.rollup_positions(stocks, _map())
    assert boards["coverage"]["matched_stocks"] == 2
    assert boards["coverage"]["total_stocks"] == 3
    assert boards["exclusive"]["半导体"]["leverage_net"] == pytest.approx(0.8)


def test_type_falls_back_to_filename(tmp_path):
    """无类型列时按文件名判型：industry_*.csv → industry。"""
    path = tmp_path / "industry_em.csv"
    path.write_text("板块,代码\n半导体,300308\n", encoding="utf-8")
    board_map = bc.load_board_map(path)
    assert board_map["board_types"] == {"半导体": "industry"}


def test_industry_hierarchy_keeps_one_board_per_stock(tmp_path, monkeypatch):
    """东财行业 I/II/III 层级：同一股出现在父子板时只保留最细的一个（exclusive 才能加总）。"""
    (tmp_path / "industry_em.csv").write_text(
        "板块名称,股票代码,板块类型\n"
        "银行,600000,行业\n"
        "银行Ⅱ,600000,行业\n"
        "半导体,300308,行业\n",
        encoding="utf-8")
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path)
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    bc._CACHE.clear()
    board_map = bc.load_board_map()
    assert board_map["stocks"]["600000"]["boards"] == ["银行Ⅱ"]
    assert board_map["stocks"]["600000"]["industry"] == "银行Ⅱ"
    assert board_map["meta"]["industry_hierarchy_trimmed"] == 1
    assert board_map["meta"]["industry_boards_used"] == 2

    stocks = {"600000": {"name": "浦发银行", "leverage": {"net": 1.0, "balance": 100.0},
                         "institution": None, "hot_money": None, "block_trade": None}}
    boards = bc.rollup_positions(stocks, board_map)
    assert set(boards["exclusive"]) == {"银行Ⅱ"}          # 父板不参与，避免重复计数
    assert boards["exclusive"]["银行Ⅱ"]["leverage_net"] == pytest.approx(1.0)


def test_index_membership_boards_filtered(tmp_path, monkeypatch):
    """上证50_/创业成份/央视50_ 等指数成份板不是产业概念 → 剔除。"""
    assert bc.is_index_membership_board("创业成份")
    assert bc.is_index_membership_board("上证50_")
    assert bc.is_index_membership_board("深证100R")      # 指数名模式，不是裸后缀
    assert bc.is_index_membership_board("沪深300")
    assert bc.is_index_membership_board("AH股")          # 上市属性板，显式名单
    assert not bc.is_index_membership_board("固态电池")
    assert not bc.is_index_membership_board("创业板")     # 无数字 → 不动
    assert not bc.is_index_membership_board("5G概念")
    (tmp_path / "concept_em.csv").write_text(
        "板块名称,股票代码,板块类型\n"
        "固态电池,300750,概念\n"
        "上证50_,600000,概念\n"
        "创业成份,300750,概念\n",
        encoding="utf-8")
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path)
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    bc._CACHE.clear()
    board_map = bc.load_board_map()
    assert set(board_map["board_types"]) == {"固态电池"}
    assert board_map["meta"]["skipped_noise_boards"] == 2


def test_style_boards_filtered(tmp_path, monkeypatch):
    """科技风格/高成长股/题材股/百日新高/证金持股 不是产业概念 → 剔除。"""
    for name in ("科技风格", "高成长股", "题材股", "百日新高", "证金持股", "基金重仓",
                 "大盘成长", "小盘价值", "中盘成长"):
        assert bc.is_style_board(name), name
    for name in ("5G概念", "固态电池", "低空经济", "半导体", "一带一路", "中特估"):
        assert not bc.is_style_board(name), name
    (tmp_path / "concept_em.csv").write_text(
        "板块名称,股票代码,板块类型\n"
        "低空经济,300750,概念\n"
        "科技风格,300750,概念\n"
        "高成长股,600000,概念\n",
        encoding="utf-8")
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path)
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    bc._CACHE.clear()
    board_map = bc.load_board_map()
    assert set(board_map["board_types"]) == {"低空经济"}
    assert board_map["meta"]["skipped_noise_boards"] == 2


def test_industry_level_prefers_second_level(tmp_path, monkeypatch):
    """Ⅲ 级碎片化（4-6 只）不适合方位聚合 → 优先取 Ⅱ，再次取 Ⅰ，最后才 Ⅲ。"""
    (tmp_path / "industry_em.csv").write_text(
        "板块名称,股票代码,板块类型\n"
        "银行,600000,行业\n"
        "银行Ⅱ,600000,行业\n"
        "国有大型银行Ⅲ,600000,行业\n"
        "煤炭,601088,行业\n",
        encoding="utf-8")
    monkeypatch.setattr(bc, "DISCOVERY_DIR", tmp_path)
    monkeypatch.setattr(bc, "CANONICAL_PATH", tmp_path / "none.csv")
    monkeypatch.setattr(bc, "FALLBACK_PATHS", ())
    bc._CACHE.clear()
    board_map = bc.load_board_map()
    assert board_map["stocks"]["600000"]["industry"] == "银行Ⅱ"
    # 只有 Ⅰ 级时用它（不被 Ⅲ 抢走时也不应空）
    assert board_map["stocks"]["601088"]["industry"] == "煤炭"
