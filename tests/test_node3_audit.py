# -*- coding: utf-8 -*-
"""Synthetic tests for scripts/audit_node3_game_engine.py (no network)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_node3_game_engine.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("audit_node3_game_engine", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_module()


def _write_capital(
    archive: Path,
    date_str: str,
    *,
    state_count: int = 2,
    metrics_rows: int = 2,
    include_sector_flow: bool = True,
    layer3_mapped_count: int = 314,
    zscore_states: int | None = None,
    zscore_value: float = 0.5,
    zscore_blocked=False,
    status: str = "normal",
    raw: str | None = None,
) -> None:
    day = archive / date_str
    day.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        (day / "capital.json").write_text(raw, encoding="utf-8")
        return
    ready_states = state_count if zscore_states is None else zscore_states
    states = {
        f"8800{i:02d}": {
            "board_code": f"8800{i:02d}",
            "capital_phase": "confirming",
            "layer3_netflow": {
                "zscore_20d": zscore_value if i <= ready_states else None,
            },
        }
        for i in range(1, state_count + 1)
    }
    payload = {
        "status": status,
        "board_capital_state": states,
        "data_quality_metrics": {
            "zscore_blocked": zscore_blocked,
            "layer3_mapped_count": layer3_mapped_count,
        },
    }
    if include_sector_flow:
        payload["evidence"] = {
            "sector_flow": {
                "sector_flow_metrics": {
                    f"8801{i:02d}": {"net_inflow": 1.0}
                    for i in range(1, metrics_rows + 1)
                }
            }
        }
    (day / "capital.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _run(archive: Path, days: int = 5) -> tuple[int, dict]:
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = mod.main(["--archive-dir", str(archive), "--days", str(days)])
    return code, json.loads(buf.getvalue())


def test_five_clean_days_ok(tmp_path):
    dates = ["20261201", "20261202", "20261203", "20261204", "20261205"]
    for d in dates:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 0
    assert report["ok"] is True
    assert report["requested_days"] == 5
    assert report["examined_days"] == 5
    assert report["clean_days"] == 5
    assert report["zscore_unlocked"] is True
    # 倒序扫描：最新日期在前
    assert [r["date"] for r in report["dates"]] == list(reversed(dates))
    first = report["dates"][0]
    assert first["state_count"] == 2
    assert first["sector_flow_metrics_count"] == 2
    assert first["layer3_mapped_count"] == 314
    assert first["zscore_ready"] == 2
    assert first["phase_counts"] == {"confirming": 2}
    assert first["zscore_blocked"] is False
    assert first["status"] == "normal"
    assert first["clean"] is True


def test_degraded_day_not_counted(tmp_path):
    _write_capital(tmp_path, "20261208", status="degraded_no_netflow")
    for d in ["20261201", "20261202", "20261203", "20261204", "20261205"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 0
    assert report["ok"] is True
    assert report["examined_days"] == 6
    assert report["clean_days"] == 5
    newest = report["dates"][0]
    assert newest["date"] == "20261208"
    assert newest["clean"] is False


def test_corrupt_file_skipped(tmp_path):
    _write_capital(tmp_path, "20261208", raw="{not json")
    for d in ["20261201", "20261202", "20261203", "20261204", "20261205"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 0
    assert report["examined_days"] == 5
    assert all(r["date"] != "20261208" for r in report["dates"])


def test_missing_capital_json_skipped(tmp_path):
    (tmp_path / "20261208").mkdir()
    for d in ["20261201", "20261202", "20261203", "20261204", "20261205"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 0
    assert report["examined_days"] == 5
    assert report["clean_days"] == 5


def test_zscore_blocked_disqualifies(tmp_path):
    _write_capital(tmp_path, "20261208", zscore_blocked=True)
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["ok"] is False
    assert report["clean_days"] == 4
    assert report["dates"][0]["zscore_blocked"] is True
    assert report["dates"][0]["clean"] is False


def test_bad_status_disqualifies(tmp_path):
    _write_capital(tmp_path, "20261208", status="failed")
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["clean_days"] == 4
    assert report["dates"][0]["clean"] is False


def test_empty_board_states_disqualifies(tmp_path):
    _write_capital(tmp_path, "20261208", state_count=0)
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["dates"][0]["state_count"] == 0
    assert report["dates"][0]["clean"] is False


def test_insufficient_clean_days_exit_1(tmp_path):
    for d in ["20261201", "20261202", "20261203"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["ok"] is False
    assert report["clean_days"] == 3


def test_non_dict_capital_json_skipped(tmp_path):
    _write_capital(tmp_path, "20261208", raw=json.dumps([1, 2, 3]))
    for d in ["20261201", "20261202", "20261203"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["examined_days"] == 3
    assert all(r["date"] != "20261208" for r in report["dates"])


def test_ignores_invalid_date_dirs_and_early_stops(tmp_path):
    (tmp_path / "not_a_date").mkdir()
    (tmp_path / "20261399").mkdir()
    for d in ["20261201", "20261202", "20261203", "20261204", "20261205", "20261130"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 0
    # 达到 5 个 clean day 后提前停止，不会继续看 20261130
    assert report["examined_days"] == 5
    assert report["dates"][-1]["date"] == "20261201"


def test_missing_sector_flow_metrics_disqualifies(tmp_path):
    # 旧归档形态：完全没有 evidence.sector_flow
    _write_capital(tmp_path, "20261208", include_sector_flow=False)
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["clean_days"] == 4
    newest = report["dates"][0]
    assert newest["sector_flow_metrics_count"] == 0
    assert newest["clean"] is False


def test_empty_sector_flow_metrics_disqualifies(tmp_path):
    _write_capital(tmp_path, "20261208", metrics_rows=0)
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["clean_days"] == 4
    newest = report["dates"][0]
    assert newest["sector_flow_metrics_count"] == 0
    assert newest["clean"] is False


def test_zero_days_does_not_examine(tmp_path):
    for d in ["20261201", "20261202", "20261203", "20261204", "20261205"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 0)

    assert code == 0
    assert report == {
        "requested_days": 0,
        "examined_days": 0,
        "clean_days": 0,
        "zscore_unlocked": True,
        "dates": [],
        "ok": True,
    }


def test_zero_days_with_missing_archive_dir(tmp_path):
    code, report = _run(tmp_path / "does_not_exist", 0)

    assert code == 0
    assert report["ok"] is True
    assert report["examined_days"] == 0
    assert report["dates"] == []


def test_zero_mapped_count_disqualifies(tmp_path):
    _write_capital(tmp_path, "20261208", layer3_mapped_count=0)
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["clean_days"] == 4
    newest = report["dates"][0]
    assert newest["layer3_mapped_count"] == 0
    assert newest["clean"] is False


def test_oldest_clean_day_zscore_unlocks(tmp_path):
    # 倒序扫描：最新的 4 天 zscore 全 null，最旧（第 5 个 clean 观察）就绪
    _write_capital(tmp_path, "20261205", zscore_states=0)
    _write_capital(tmp_path, "20261204", zscore_states=0)
    _write_capital(tmp_path, "20261203", zscore_states=0)
    _write_capital(tmp_path, "20261202", zscore_states=0)
    _write_capital(tmp_path, "20261201")

    code, report = _run(tmp_path, 5)

    assert code == 0
    assert report["ok"] is True
    assert report["clean_days"] == 5
    assert report["zscore_unlocked"] is True
    assert [r["zscore_ready"] for r in report["dates"]] == [0, 0, 0, 0, 2]
    assert report["dates"][-1]["date"] == "20261201"


def test_all_zscore_null_not_unlocked(tmp_path):
    for d in ["20261201", "20261202", "20261203", "20261204", "20261205"]:
        _write_capital(tmp_path, d, zscore_states=0)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["ok"] is False
    assert report["clean_days"] == 5
    assert report["zscore_unlocked"] is False
    assert all(r["zscore_ready"] == 0 for r in report["dates"])
    assert all(r["clean"] is True for r in report["dates"])


def test_newest_zscore_ready_does_not_unlock(tmp_path):
    # 只有最新一天 zscore 就绪，最旧观察未就绪 -> 不解锁
    _write_capital(tmp_path, "20261205")
    for d in ["20261201", "20261202", "20261203", "20261204"]:
        _write_capital(tmp_path, d, zscore_states=0)

    code, report = _run(tmp_path, 5)

    assert code == 1
    assert report["ok"] is False
    assert report["clean_days"] == 5
    assert report["zscore_unlocked"] is False
    assert report["dates"][0]["zscore_ready"] == 2
    assert report["dates"][-1]["zscore_ready"] == 0
