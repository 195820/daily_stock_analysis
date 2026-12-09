# -*- coding: utf-8 -*-
"""Node 6 板块名/资金流查表工具（`src/got/node6/flow_lookup.py`）验收。

覆盖：泛化后缀剥离/拆词、精确/别名/泛化/窄目标匹配、资金流映射两阶段查找、
别名表代理命中、别名文件缺失降级、数值转换与非法值跳过。
"""

import json

import pytest

from src.got import board_aliases
from src.got.node6 import flow_lookup


@pytest.fixture
def empty_aliases(monkeypatch):
    """隔离真实 data/capital_flow_aliases.json，避免测试依赖外部数据。"""
    monkeypatch.setattr(flow_lookup, "load_capital_flow_aliases", lambda *a, **k: {})


def test_strip_generic_suffix_and_split():
    assert flow_lookup.strip_generic_suffix("AIGC概念") == "AIGC"
    assert flow_lookup.strip_generic_suffix("半导体") == "半导体"
    # 纯 "概念" 不剥离（长度不小于后缀）
    assert flow_lookup.strip_generic_suffix("概念") == "概念"

    parts = flow_lookup.split_sector_name("半导体概念")
    assert parts[0] == "半导体"
    assert "概念" not in parts


def test_match_sector_exact():
    assert flow_lookup.match_sector("半导体", "半导体") == (True, "exact")


def test_match_sector_alias_variant(monkeypatch):
    """别名变体交叉命中：归一化不相等，但变体集合有交集。"""
    monkeypatch.setattr(board_aliases, "normalize_sector_name", lambda name: name)
    monkeypatch.setattr(
        board_aliases,
        "sector_name_variants",
        lambda name: {"甲板块", "共同别名"} if name == "甲板块" else {"乙板块", "共同别名"},
    )
    assert flow_lookup.match_sector("甲板块", "乙板块") == (True, "alias")


def test_match_sector_generic_root():
    assert flow_lookup.match_sector("新能源", "新能源车") == (True, "generic")


def test_match_sector_narrow_target():
    assert flow_lookup.match_sector("半导体设备", "半导体设备制造") == (True, "narrow")


def test_lookup_flow_map_exact_numeric_conversion(empty_aliases):
    flow, matched_name = flow_lookup.lookup_flow_map("半导体", {"半导体": "12.5"})
    assert flow == 12.5
    assert isinstance(flow, float)
    assert matched_name == "半导体"


def test_lookup_flow_map_rejects_generic(empty_aliases):
    assert flow_lookup.lookup_flow_map("新能源", {"新能源车": 9.0}) == (None, None)


def test_lookup_flow_map_rejects_narrow(empty_aliases):
    assert flow_lookup.lookup_flow_map(
        "半导体设备", {"半导体设备制造": 8.0}
    ) == (None, None)


def test_lookup_flow_map_skips_invalid_numeric(empty_aliases):
    assert flow_lookup.lookup_flow_map("半导体", {"半导体": "bad"}) == (None, None)


def test_lookup_flow_map_alias_table_proxy(tmp_path, monkeypatch):
    alias_file = tmp_path / "capital_flow_aliases.json"
    alias_file.write_text(
        json.dumps(
            {"aliases": {"航空": {"targets": ["大飞机"], "source": "test"}}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    real_loader = flow_lookup.load_capital_flow_aliases
    monkeypatch.setattr(
        flow_lookup,
        "load_capital_flow_aliases",
        lambda *a, **k: real_loader(alias_file),
    )

    # 阶段 1 原名匹配失败（"航空"仅 2 字，不足子串门槛），阶段 2 别名代理板命中
    assert flow_lookup.lookup_flow_map("航空", {"大飞机": 3.2}) == (3.2, "大飞机")


def test_load_capital_flow_aliases_missing_file(tmp_path):
    missing = tmp_path / "not_exists.json"
    assert flow_lookup.load_capital_flow_aliases(missing) == {}
