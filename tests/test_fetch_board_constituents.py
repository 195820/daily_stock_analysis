# -*- coding: utf-8 -*-
"""成分表抓取脚本（scripts/fetch_board_constituents.py）的离线部分。

不触网：只测 URL 打印、浏览器保存响应的解析、CSV 写出、断点续抓、单板块失败不中断。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_board_constituents as fb  # noqa: E402


def _payload(rows, total=None):
    return {"rc": 0, "data": {"total": total if total is not None else len(rows), "diff": rows}}


def test_urls_mode_prints_board_and_member_urls(capsys):
    fb.print_urls(kinds=["industry"], board_codes=["BK0475"])
    out = capsys.readouterr().out
    assert "fs=m:90+t:2" in out
    assert "fs=b:BK0475" in out
    assert "boards_industry.json" in out
    assert "members_BK0475.json" in out


def test_from_saved_builds_csv(tmp_path):
    saved = tmp_path / "saved"
    saved.mkdir()
    (saved / "boards_industry.json").write_text(
        json.dumps(_payload([{"f12": "BK0475", "f14": "银行"}])), encoding="utf-8")
    (saved / "members_BK0475.json").write_text(
        json.dumps(_payload([{"f12": "600000", "f14": "浦发银行"},
                             {"f12": "601318", "f14": "中国平安"}])), encoding="utf-8")
    out_dir = tmp_path / "out"
    results = fb.run_from_saved(saved, out_dir=out_dir)
    assert results["industry"] == 2
    text = (out_dir / "industry_em.csv").read_text(encoding="utf-8-sig")
    header, *rows = text.strip().splitlines()
    assert header == "板块名称,板块代码,股票代码,股票名称,板块类型"
    assert "银行,BK0475,600000,浦发银行,industry" in rows


def test_from_saved_without_board_list_uses_code_as_name(tmp_path):
    saved = tmp_path / "saved"
    saved.mkdir()
    (saved / "members_BK0999.json").write_text(
        json.dumps(_payload([{"f12": "000001", "f14": "平安银行"}])), encoding="utf-8")
    results = fb.run_from_saved(saved, out_dir=tmp_path / "out")
    # 无板块列表 → 类型 unknown，仍写出（loader 会按 unknown 落入 overlapping）
    assert results.get("unknown") == 1


def test_run_fetch_writes_rows_and_resumes(tmp_path, monkeypatch):
    calls = {"list": 0, "members": 0}
    monkeypatch.setattr(fb, "fetch_board_list", lambda kind, delay=0: (
        calls.__setitem__("list", calls["list"] + 1) or
        [{"code": "BK0001", "name": "板块甲"}, {"code": "BK0002", "name": "板块乙"}]
    ))

    def _members(code, delay=0):
        calls["members"] += 1
        return [{"code": "600000", "name": "浦发银行"}] if code == "BK0001" else [
            {"code": "000001", "name": "平安银行"}]

    monkeypatch.setattr(fb, "fetch_members", _members)
    out_dir = tmp_path / "out"
    first = fb.run_fetch(["industry"], out_dir=out_dir, delay=0)
    assert first["industry"] == 2
    assert calls["members"] == 2
    assert json.loads((out_dir / ".progress_industry.json").read_text(encoding="utf-8")) == [
        "BK0001", "BK0002"]

    # 重跑：全部已完成 → 不再请求成分，也不重写 CSV
    second = fb.run_fetch(["industry"], out_dir=out_dir, delay=0)
    assert second["industry"] == 0
    assert calls["members"] == 2


def test_resume_uses_csv_when_progress_lost(tmp_path, monkeypatch):
    """写完 CSV 但没来得及记进度就被杀 → 重跑按 CSV 里的板块跳过，不重复抓。"""
    calls = {"members": 0}
    monkeypatch.setattr(fb, "fetch_board_list", lambda kind, delay=0: [
        {"code": "BK0001", "name": "板块甲"}])

    def _members(code, delay=0):
        calls["members"] += 1
        return [{"code": "600000", "name": "浦发银行"}]

    monkeypatch.setattr(fb, "fetch_members", _members)
    out_dir = tmp_path / "out"
    fb.run_fetch(["industry"], out_dir=out_dir, delay=0)
    assert calls["members"] == 1
    (out_dir / ".progress_industry.json").unlink()   # 模拟进度丢失
    second = fb.run_fetch(["industry"], out_dir=out_dir, delay=0)
    assert second["industry"] == 0
    assert calls["members"] == 1
    assert "BK0001" in fb.boards_in_csv(out_dir / "industry_em.csv")


def test_append_does_not_duplicate_header(tmp_path):
    path = tmp_path / "industry_em.csv"
    fb._append_rows(path, [{"board_name": "甲", "board_code": "BK1", "code": "600000",
                            "name": "浦发银行", "board_type": "industry"}])
    fb._append_rows(path, [{"board_name": "乙", "board_code": "BK2", "code": "000001",
                            "name": "平安银行", "board_type": "industry"}])
    lines = path.read_text(encoding="utf-8-sig").strip().splitlines()
    assert lines[0] == "板块名称,板块代码,股票代码,股票名称,板块类型"
    assert sum(1 for line in lines if line.startswith("板块名称")) == 1
    assert len(lines) == 3


def test_run_fetch_skips_failed_board(tmp_path, monkeypatch):
    monkeypatch.setattr(fb, "fetch_board_list", lambda kind, delay=0: [
        {"code": "BK0001", "name": "板块甲"}, {"code": "BK0002", "name": "板块乙"}])
    monkeypatch.setattr(fb, "fetch_members", lambda code, delay=0: (
        [] if code == "BK0002" else [{"code": "600000", "name": "浦发银行"}]))
    results = fb.run_fetch(["industry"], out_dir=tmp_path / "out", delay=0)
    assert results["industry"] == 1
    progress = json.loads((tmp_path / "out" / ".progress_industry.json").read_text(encoding="utf-8"))
    assert progress == ["BK0001"]  # 失败板块不记进度，下次重抓


def test_run_fetch_board_codes_mode_skips_list(tmp_path, monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("不应拉板块列表")

    monkeypatch.setattr(fb, "fetch_board_list", _boom)
    monkeypatch.setattr(fb, "fetch_members", lambda code, delay=0: [
        {"code": "600000", "name": "浦发银行"}])
    results = fb.run_fetch(["industry"], out_dir=tmp_path / "out", delay=0,
                           board_codes=["BK0475"])
    assert results["industry"] == 1
    assert "BK0475" in (tmp_path / "out" / "industry_em.csv").read_text(encoding="utf-8-sig")


def test_run_fetch_reports_zero_when_board_list_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(fb, "fetch_board_list", lambda kind, delay=0: [])
    results = fb.run_fetch(["concept"], out_dir=tmp_path / "out", delay=0)
    assert results["concept"] == 0


def test_csv_output_is_readable_by_loader(tmp_path, monkeypatch):
    """端到端契约：脚本产出的 CSV 能被 board_constituents 直接解析。"""
    from src.got.board_constituents import load_board_map

    monkeypatch.setattr(fb, "fetch_board_list", lambda kind, delay=0: [
        {"code": "BK0475", "name": "银行"}])
    monkeypatch.setattr(fb, "fetch_members", lambda code, delay=0: [
        {"code": "600000", "name": "浦发银行"}])
    out_dir = tmp_path / "out"
    fb.run_fetch(["industry"], out_dir=out_dir, delay=0)
    board_map = load_board_map(out_dir / "industry_em.csv")
    assert board_map["board_types"] == {"银行": "industry"}
    assert board_map["stocks"]["600000"]["industry"] == "银行"


def test_dedupe_csv_drops_repeated_board_rows(tmp_path):
    path = tmp_path / "industry_em.csv"
    row = {"board_name": "甲", "board_code": "BK1", "code": "600000",
           "name": "浦发银行", "board_type": "industry"}
    fb._append_rows(path, [row])
    fb._append_rows(path, [row])            # 模拟并发/重跑重复追加
    kept, dropped = fb.dedupe_csv(path)
    assert (kept, dropped) == (1, 1)
    assert len(path.read_text(encoding="utf-8-sig").strip().splitlines()) == 2
