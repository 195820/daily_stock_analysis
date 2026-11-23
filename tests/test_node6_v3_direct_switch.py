# -*- coding: utf-8 -*-
"""Node 6 v3 直接切换判定器 + 回测原语（B4–B6）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "scripts" / "audit_node6_v3_design.py"
EVAL = ROOT / "scripts" / "evaluate_node6_v3_direct_switch.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = _load(AUDIT, "audit_node6_v3_design_ds")
evaluator = _load(EVAL, "evaluate_node6_v3_direct_switch_ds")


def _stage(hash_value: str, thresholds_hash: str, **extra):
    return {
        "stage": "x",
        "protocol_sha256": hash_value,
        "thresholds_sha256": thresholds_hash,
        "status": "ok",
        "n_days": 32,
        "n_blocks": 7,
        "effective_days": 6.4,
        "coverage": 0.8,
        "tie_rate": 0.2,
        **extra,
    }


def _n_row(mean: float = 0.01, ci: tuple[float, float] = (0.004, 0.02),
           win: float = 0.6) -> dict:
    return {
        "mean": mean,
        "ci95": list(ci),
        "n_days": 32,
        "n_blocks": 7,
        "effective_days": 6.4,
        "pick_win_rate": win,
        "day_win_rate": win,
        "marginal": {"mean": 0.001},
        "blocks": [
            {"start": "a", "end": "b", "n": 10, "mean": 0.01, "win_rate": 0.6},
            {"start": "c", "end": "d", "n": 10, "mean": 0.02, "win_rate": 0.6},
            {"start": "e", "end": "f", "n": 12, "mean": 0.005, "win_rate": 0.6},
        ],
    }


def test_stability_blocks_three_contiguous():
    by_day = {
        f"2026-01-{idx + 1:02d}": [0.01 if idx < 3 else -0.01]
        for idx in range(6)
    }
    blocks = audit._stability_blocks(by_day)
    assert len(blocks) == 3
    assert [row["n"] for row in blocks] == [2, 2, 2]
    assert blocks[0]["mean"] == pytest.approx(0.01)
    assert blocks[-1]["mean"] == pytest.approx(-0.01)


def test_freeze_n_requires_contiguous_positive_grid():
    grid = {
        "3": {"h5": _n_row()},
        "5": {"h5": _n_row(mean=0.012)},
        "8": {"h5": _n_row(ci=(-0.001, 0.02))},
        "10": {"h5": _n_row()},
    }
    freeze = audit.freeze_n_from_grid(grid, pick_win_rate_min=0.55)
    assert freeze["frozen_n"] == 5
    assert freeze["chain"] == [3, 5]


def test_freeze_n_none_when_first_grid_fails():
    freeze = audit.freeze_n_from_grid(
        {"3": {"h5": _n_row(win=0.4)}}, pick_win_rate_min=0.55,
    )
    assert freeze["frozen_n"] is None


def test_max_drawdown_and_non_overlapping_days():
    assert audit._max_drawdown([0.1, -0.2, 0.05]) == pytest.approx(-0.2)
    book = type("Book", (), {"dates": [f"d{i}" for i in range(10)]})()
    assert audit._non_overlapping_days([f"d{i}" for i in range(6)], book, 5) == ["d0", "d5"]


def _write_fixture(tmp_path: Path, *, tie_rate: float = 0.2, bad_hash: bool = False):
    prereg = tmp_path / "prereg.md"
    prereg.write_text("frozen protocol", encoding="utf-8")
    thresholds = tmp_path / "thresholds.json"
    config = {
        "primary_arm": "R",
        "fallback_arm": "G",
        "veto_pack": "risk_only",
        "main_n": 10,
        "pick_win_rate_min": 0.55,
        "day_win_rate_min": 0.55,
        "coverage_floor": 0.6,
        "min_days": 10,
        "min_effective_days": 6,
        "tie_rate_max": 0.5,
        "stability_blocks_positive_min": 2,
        "worst_block_min": -0.01,
    }
    thresholds.write_text(json.dumps(config), encoding="utf-8")
    protocol_hash = hashlib.sha256(prereg.read_bytes()).hexdigest()
    thresholds_hash = hashlib.sha256(thresholds.read_bytes()).hexdigest()
    if bad_hash:
        protocol_hash = "deadbeef"
    grid = {
        str(n): {"h5": _n_row(), "h10": _n_row(mean=0.005)}
        for n in (3, 5, 8, 10, 12, 15, 20, 30)
    }
    portfolio = _stage(protocol_hash, thresholds_hash, n_grid=grid)
    portfolio["stage"] = "portfolio"
    portfolio["tie_rate"] = tie_rate
    portfolio["data"] = {"veto_pack": "risk_only"}
    portfolio["horizons"] = {
        "h5": {
            "v3_minus_b0": {"mean": 0.01, "ci95": [0.005, 0.02],
                            "blocks": _n_row()["blocks"]},
            "max_dd_gap": 0.005,
            "max_dd": -0.02,
            "b0_max_dd": -0.025,
            "cost": {"0.001": {"net_point": 0.002}},
        },
        "h10": {"v3_minus_b0": {"mean": 0.005, "ci95": [-0.002, 0.01]}},
    }
    paths = {
        "veto_aperture": _stage(protocol_hash, thresholds_hash),
        "a6_live": _stage(protocol_hash, thresholds_hash),
        "attr": _stage(protocol_hash, thresholds_hash),
        "portfolio": portfolio,
    }
    for name, payload in paths.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")
    return prereg, thresholds, tmp_path


def _patch(monkeypatch, tmp_path: Path, prereg: Path, thresholds: Path):
    monkeypatch.setattr(evaluator, "PREREG", prereg)
    monkeypatch.setattr(evaluator, "THRESHOLDS", thresholds)
    monkeypatch.setattr(
        evaluator, "STAGES",
        {
            "veto_aperture": tmp_path / "veto_aperture.json",
            "a6_live": tmp_path / "a6_live.json",
            "attr": tmp_path / "attr.json",
            "portfolio": tmp_path / "portfolio.json",
        },
    )


def test_evaluator_switches_when_all_checks_pass(monkeypatch, tmp_path):
    prereg, thresholds, data_dir = _write_fixture(tmp_path)
    _patch(monkeypatch, data_dir, prereg, thresholds)
    decision = evaluator.evaluate()
    assert decision["decision"] == "switch"
    assert decision["arm"] == "R"
    assert decision["n"] == 30
    assert all(row["pass"] for row in decision["checks"])


def test_evaluator_holds_on_failed_metric(monkeypatch, tmp_path):
    prereg, thresholds, data_dir = _write_fixture(tmp_path, tie_rate=0.9)
    _patch(monkeypatch, data_dir, prereg, thresholds)
    decision = evaluator.evaluate()
    assert decision["decision"] == "hold"
    assert "check_failed:tie_rate" in decision["reasons"]


def test_evaluator_invalid_on_hash_mismatch(monkeypatch, tmp_path):
    prereg, thresholds, data_dir = _write_fixture(tmp_path, bad_hash=True)
    _patch(monkeypatch, data_dir, prereg, thresholds)
    decision = evaluator.evaluate()
    assert decision["decision"] == "invalid"
    assert any(reason.startswith("protocol_hash_mismatch") for reason in decision["reasons"])


def test_portfolio_stage_smoke_cash_scaled(monkeypatch):
    from datetime import date, timedelta
    from types import SimpleNamespace

    from src.got.schemas import LifecycleInfo, SectorDetail

    start = date(2026, 1, 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(20)]
    payload = {
        code: {
            "name": name,
            "dates": dates,
            "open": [100.0 + i for i in range(20)],
            "close": [101.0 + i for i in range(20)],
            "high": [101.0 + i for i in range(20)],
            "low": [99.0 + i for i in range(20)],
            "volume": [1.0] * 20,
        }
        for code, name in (("BK01", "甲板块"), ("BK02", "乙板块"))
    }
    book = audit.PriceBook(payload)

    def _detail(code, name, strength):
        return SectorDetail(
            code=code, name=name, strength_score=strength, lane_hint="mainline",
            frame_group="族甲", indicators={"ma60_bias": 0.1},
            lifecycle=LifecycleInfo(
                phase="acceleration", days_since_launch=5, continuous_phase="expansion",
                anchor_date=start, phase_dwell=5, healthy_days=5, data_status="ok",
                time_weight=1.0,
            ),
        )

    sector = SimpleNamespace(
        features=[_detail("BK01", "甲板块", 60.0), _detail("BK02", "乙板块", 55.0)],
        candidate_universe=["BK01", "BK02"],
        holdings_sectors=[],
        ths_hot_sectors={},
    )
    contexts = {
        "sector": sector,
        "capital": SimpleNamespace(evidence=SimpleNamespace(
            sector_flow={"sector_flow_all_3d": {"甲板块": 5.0}},
        )),
        "news": SimpleNamespace(catalyst_calendar=None, board_news_evidence={}),
        "sentiment": SimpleNamespace(status="normal", hot_topics=[], sentiment_score=0.0),
        "market": SimpleNamespace(position_limit=0.6),
    }
    monkeypatch.setattr(audit, "_evidence_days", lambda: [start])
    monkeypatch.setattr(audit, "_contexts", lambda day: contexts)
    monkeypatch.setattr(
        audit, "_regime_for_day",
        lambda day: SimpleNamespace(risk_budget=0.8, transition_count=0),
    )
    out = audit.stage_portfolio(book, veto_pack="no_veto", n=1)
    assert out["status"] == "ok"
    assert out["horizons"]["h5"]["v3_abs"]["mean"] > 0
    assert out["horizons"]["h10"]["v3_abs"]["mean"] > 0
    assert set(out["horizons"]["h5"]["cost"]) == {"0.0", "0.001", "0.002"}
    assert out["horizons"]["h5"]["cost"]["0.0"]["net_point"] > out["horizons"]["h5"]["cost"]["0.002"]["net_point"]


def test_a6_live_not_evaluated_without_replay_files(monkeypatch, tmp_path):
    book = audit.PriceBook({})
    monkeypatch.setattr(audit, "A6_REPLAY_DIR", tmp_path / "none")
    out = audit.stage_a6_live(book)
    assert out["status"] == "not_evaluated"
    assert out["reason"] == "no_replay_files"


def test_attr_not_evaluated_before_20_day_gate(monkeypatch, tmp_path):
    attr_dir = tmp_path / "attr"
    attr_dir.mkdir()
    (attr_dir / "2026-01-01.json").write_text(json.dumps({
        "date": "2026-01-01", "status": "ok",
        "coverage": {"coverage": 0.9}, "trace": {"invalid": 0, "cluster_count": 10},
        "board_news_evidence": {},
    }), encoding="utf-8")
    monkeypatch.setattr(audit, "ATTR_DIR", attr_dir)
    monkeypatch.setattr(audit, "ATTR_COMPARE", tmp_path / "none.json")
    out = audit.stage_attr(audit.PriceBook({}))
    assert out["status"] == "not_evaluated"
    assert out["data"]["attr_gate"]["days_ok"] is False
