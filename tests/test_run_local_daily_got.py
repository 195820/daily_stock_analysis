# -*- coding: utf-8 -*-
"""Tests for the local daily GOT Phase 1 runner (scripts/run_local_daily_got.py).

覆盖：
- 命令装配顺序与参数（PIT / margin / supply）；
- PIT 成分表缺失时的 replay 回退选择；
- `--reset-context` 仅归档、不删除跨日上下文与 EMA 基线；
- 摘要 payload 的防御式装配（无 subprocess / 无网络 / 无 LLM）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.run_local_daily_got import (
    _archive_contexts,
    _build_commands,
    _build_summary_payload,
    _parse_date,
    _select_supply_constituents,
    _validate_supply_snapshot,
)

AS_OF = "2026-12-09"


def _touch(path: Path, text: str = "{}") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _pit_constituents(root: Path, as_of: str = AS_OF) -> Path:
    return _touch(root / "data" / "pit" / "tdx" / as_of / "tdx_board_constituents.json")


def test_default_command_order_and_flags(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pit_path = _pit_constituents(tmp_path)
    commands = _build_commands(AS_OF, repo_root=tmp_path, fresh_supply=False)

    assert len(commands) == 3
    pit_cmd, margin_cmd, supply_cmd = commands

    assert pit_cmd[0] == sys.executable
    assert pit_cmd[1].endswith("archive_pit_tdx_snapshot.py")
    assert pit_cmd[2:] == ["--date", AS_OF, "--refresh"]

    assert margin_cmd[:3] == [sys.executable, "-m", "src.got.node3.margin_cache"]
    assert margin_cmd[margin_cmd.index("--date") + 1] == AS_OF
    assert margin_cmd[margin_cmd.index("--days-back") + 1] == "3"

    assert supply_cmd[1].endswith("build_defensive_supply.py")
    assert supply_cmd[supply_cmd.index("--date") + 1] == AS_OF
    assert Path(supply_cmd[supply_cmd.index("--constituents") + 1]) == pit_path


def test_reuse_local_pit_and_skip_flags(tmp_path: Path):
    commands = _build_commands(
        AS_OF,
        repo_root=tmp_path,
        reuse_local_pit=True,
        skip_margin=True,
        skip_supply=True,
    )
    assert len(commands) == 1
    assert commands[0][-1] == "--allow-stale"
    assert "--refresh" not in commands[0]

    assert _build_commands(
        AS_OF,
        repo_root=tmp_path,
        skip_pit=True,
        skip_margin=True,
        skip_supply=True,
    ) == []


def test_supply_constituents_prefers_pit(tmp_path: Path):
    pit_path = _pit_constituents(tmp_path)
    path, source = _select_supply_constituents(tmp_path, AS_OF)
    assert path == pit_path
    assert source == "pit"


def test_supply_constituents_falls_back_to_replay(tmp_path: Path):
    replay = tmp_path / "data" / "_replay" / "tdx_board_constituents.json"
    path, source = _select_supply_constituents(tmp_path, AS_OF)
    assert path == replay
    assert source == "replay"

    commands = _build_commands(
        AS_OF, repo_root=tmp_path, skip_pit=True, skip_margin=True, fresh_supply=False,
    )
    supply_cmd = commands[0]
    assert Path(supply_cmd[supply_cmd.index("--constituents") + 1]) == replay


def test_fresh_supply_uses_1330_collector(tmp_path: Path):
    commands = _build_commands(
        AS_OF, repo_root=tmp_path, skip_pit=True, skip_margin=True, fresh_supply=True,
    )
    supply_cmd = commands[0]
    assert supply_cmd[1].endswith("collect_intraday_1330_snapshot.py")
    assert "--build-supply" in supply_cmd and "--require-fresh" in supply_cmd
    assert "--skip-fetch" not in supply_cmd

    snapshot = _touch(tmp_path / "data" / "intraday_1330" / f"{AS_OF}.parquet")
    assert snapshot.is_file()
    commands = _build_commands(
        AS_OF, repo_root=tmp_path, skip_pit=True, skip_margin=True, fresh_supply=True,
    )
    assert "--skip-fetch" in commands[0]


def test_validate_supply_snapshot_rejects_degenerate(tmp_path: Path):
    supply_dir = tmp_path / "data" / "defensive_supply"
    path = supply_dir / f"{AS_OF}.json"

    ok, detail = _validate_supply_snapshot(tmp_path, AS_OF)
    assert not ok and "不存在" in detail

    _touch(path, json.dumps({
        "meta": {"n_stocks": 0, "tier_counts": {"veto_shell": 339}},
    }))
    ok, detail = _validate_supply_snapshot(tmp_path, AS_OF)
    assert not ok and "stocks=0" in detail

    _touch(path, json.dumps({
        "meta": {"n_stocks": 5216, "tier_counts": {"veto_shell": 339}},
    }))
    ok, detail = _validate_supply_snapshot(tmp_path, AS_OF)
    assert not ok and "active+dormant=0" in detail

    _touch(path, json.dumps({
        "meta": {
            "n_stocks": 5216,
            "tier_counts": {"active_core": 221, "dormant": 95, "veto_shell": 23},
        },
    }))
    ok, detail = _validate_supply_snapshot(tmp_path, AS_OF)
    assert ok and "active+dormant=316" in detail


def test_reset_context_archives_without_deleting(tmp_path: Path):
    context_dir = tmp_path / "data" / "aggregator_contexts"
    previous_a = _touch(context_dir / "previous_context_20261208.json")
    previous_b = _touch(context_dir / "previous_context_20261209.json")
    baseline = _touch(context_dir / "ema_baseline.json")
    unrelated = _touch(context_dir / "notes.txt", "keep")

    now = datetime(2026, 12, 9, 3, 15, 0, tzinfo=timezone.utc)
    archived = _archive_contexts(tmp_path, now=now)

    assert archived == context_dir / "_reset_20261209T031500Z"
    assert sorted(path.name for path in archived.iterdir()) == [
        "ema_baseline.json",
        "previous_context_20261208.json",
        "previous_context_20261209.json",
    ]
    assert not previous_a.exists()
    assert not previous_b.exists()
    assert not baseline.exists()
    assert unrelated.exists()


def test_reset_context_no_files_returns_none(tmp_path: Path):
    assert _archive_contexts(tmp_path) is None


def test_reset_context_same_second_uses_suffix(tmp_path: Path):
    context_dir = tmp_path / "data" / "aggregator_contexts"
    _touch(context_dir / "previous_context_20261208.json")
    now = datetime(2026, 12, 9, 3, 15, 0, tzinfo=timezone.utc)
    first = _archive_contexts(tmp_path, now=now)
    assert first is not None

    _touch(context_dir / "previous_context_20261209.json")
    second = _archive_contexts(tmp_path, now=now)
    assert second == context_dir / "_reset_20261209T031500Z_1"
    assert (second / "previous_context_20261209.json").exists()


def test_summary_payload_defensive_fields():
    intel = SimpleNamespace(
        sector_name="半导体",
        sector_code="880001",
        classification="actionable",
        composite_score=0.81,
        confidence=0.72,
        reasoning="资金确认",
        policy_version="v5_defensive",
    )
    holding = SimpleNamespace(
        sector_name="银行",
        sector_code="880002",
        classification="watch",
        composite_score=0.40,
        confidence=0.30,
        reasoning="持仓旁路",
        policy_version="v5_defensive",
    )
    unified = SimpleNamespace(
        node6_v5_meta={
            "counts": {"actionable": 1, "watch": 1},
            "watch_alerts": [{"level": "alert", "name": "银行"}],
        },
        confirmed_sectors=[intel],
        holdings_intel=[holding],
    )

    payload = _build_summary_payload(unified, AS_OF)

    assert payload["as_of"] == AS_OF
    assert payload["watch_alerts"] == [{"level": "alert", "name": "银行"}]
    assert payload["meta"]["watch_alerts"] == 1
    assert payload["meta"]["as_of"] == AS_OF
    assert [row["classification"] for row in payload["actionable"]] == ["actionable"]
    assert [row["sector_name"] for row in payload["intels"]] == ["半导体", "银行"]


def test_summary_payload_tolerates_empty_context():
    payload = _build_summary_payload(SimpleNamespace(), AS_OF)
    assert payload["meta"] == {"as_of": AS_OF}
    assert payload["watch_alerts"] == []
    assert payload["intels"] == []


def test_parse_date_normalizes_and_rejects_bad_input():
    assert _parse_date("2026-12-09") == "2026-12-09"
    assert _parse_date("2026-12-09T13:15:00") == "2026-12-09"
    with pytest.raises(argparse.ArgumentTypeError):
        _parse_date("2026-13-99")
