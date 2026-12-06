"""Offline tests for the GOT v7 TDX industry snapshot loader."""

from __future__ import annotations

import pytest

from src.got.v7.industry import (
    PIT_NOTE,
    UNKNOWN_INDUSTRY,
    IndustryMap,
    load_industry_map,
)

TDXHY_CFG = """\
0|000001|T1001|||X500102
0|000002|T9999|||X500102
0|000003|T9998|||X9999
0|000005|T1003|||X500103
0|000004|T1002|||X500103
1|600000|T1001|||X8888
2|920001|T1001|||X500102
0|ABC123|T1001|||X500102
0|0000AB|T1001|||X500102
0|000099|T1001
"""

INCON_DAT = """\
#ZJHHY
A|农业
#TDXNHY
T1001|银行
T1002|保险
T1003|
#TDXXHYFL
T1001|错误名
#TDXRSHY
X500102|其他银行
X500103|其他保险
X8888|不应使用
"""


@pytest.fixture()
def parts_dir(tmp_path):
    (tmp_path / "tdxhy.cfg").write_bytes(TDXHY_CFG.encode("gbk"))
    (tmp_path / "incon.dat").write_bytes(INCON_DAT.encode("gbk"))
    return tmp_path


def test_returns_industry_map(parts_dir):
    result = load_industry_map(parts_dir)
    assert isinstance(result, IndustryMap)
    assert result.pit_note == PIT_NOTE
    assert PIT_NOTE == "静态 tdxhy.cfg 快照，非历史 PIT；行业归属前视风险已在报告披露"
    assert "tdxhy.cfg" in result.source
    assert "incon.dat" in result.source


def test_t_code_name_preferred(parts_dir):
    result = load_industry_map(parts_dir)
    # T1001 -> 银行, even though X8888 would say 不应使用.
    assert result.code_to_name["600000"] == "银行"
    assert result.code_to_name["000001"] == "银行"


def test_falls_back_to_x_name(parts_dir):
    result = load_industry_map(parts_dir)
    # T9999 is absent; X500102 provides the name.
    assert result.code_to_name["000002"] == "其他银行"
    # Empty T name counts as missing; X500103 provides the name.
    assert result.code_to_name["000005"] == "其他保险"


def test_unknown_name_falls_back_to_other(parts_dir):
    result = load_industry_map(parts_dir)
    assert result.code_to_name["000003"] == UNKNOWN_INDUSTRY == "其他"


def test_only_six_digit_numeric_codes(parts_dir):
    result = load_industry_map(parts_dir)
    assert "ABC123" not in result.code_to_name
    assert "0000AB" not in result.code_to_name
    # Malformed row with fewer than six fields is skipped.
    assert "000099" not in result.code_to_name
    # BSE market rows with six-digit numeric codes are kept.
    assert result.code_to_name["920001"] == "银行"


def test_unknown_code_absent(parts_dir):
    result = load_industry_map(parts_dir)
    assert "000999" not in result.code_to_name
    all_grouped = {code for codes in result.name_to_codes.values() for code in codes}
    assert "000999" not in all_grouped


def test_name_to_codes_includes_all_groups_and_sorts(parts_dir):
    result = load_industry_map(parts_dir)
    assert result.name_to_codes["银行"] == ["000001", "600000", "920001"]
    assert result.name_to_codes["其他"] == ["000003"]
    # Group of one (<5) is still present; filtering is a consumer decision.
    assert result.name_to_codes["保险"] == ["000004"]
    assert result.name_to_codes["其他银行"] == ["000002"]
    assert result.name_to_codes["其他保险"] == ["000005"]

    for codes in result.name_to_codes.values():
        assert codes == sorted(codes)
    assert {code for codes in result.name_to_codes.values() for code in codes} == set(
        result.code_to_name
    )


def test_section_boundaries_prevent_name_leakage(parts_dir):
    result = load_industry_map(parts_dir)
    # #TDXNHY names are not overwritten by the later #TDXXHYFL section.
    assert result.code_to_name["000001"] == "银行"
    assert "错误名" not in result.name_to_codes


def test_deterministic_across_loads(parts_dir):
    first = load_industry_map(parts_dir)
    second = load_industry_map(parts_dir)
    third = load_industry_map(str(parts_dir))
    assert first == second == third
    assert first.code_to_name == dict(sorted(first.code_to_name.items()))
    assert list(first.name_to_codes) == sorted(first.name_to_codes)
    assert all(len(code) == 6 and code.isdigit() for code in first.code_to_name)


def test_missing_files_raise(tmp_path):
    with pytest.raises(FileNotFoundError, match="tdxhy.cfg"):
        load_industry_map(tmp_path)
