# -*- coding: utf-8 -*-
"""Node 7 / Phase 2 端到端隔离回归。

覆盖：
- 真实 ``scripts/run_phase2.py main()`` 主路径：归档读取 → Node 7 薄壳 →
  trade_plans 装配 → archive_phase2 落盘；
- 三只持仓的确定性处置（reduce / alert / hold），其中 reduce 必须产出卖出；
- 有 actionable 板块 + 防御供数 + 现金时，必须产出买入建议；
- ``scripts/run_local_daily_got.build_parser()`` 的 ``--include-phase2`` 与
  ``_run_phase1(..., phase1_only=False)`` 的参数透传。

隔离约束：临时 ``DATABASE_PATH``、临时归档日期（20991231）、固定价格源，
不触网、不调用 LLM；结束后删除临时归档目录与临时数据库。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

from src.config import Config
from src.storage import DatabaseManager, TradePlanRecord

REPO_ROOT = Path(__file__).resolve().parents[1]
GOT_DAILY = REPO_ROOT / "data" / "got_daily"

SOURCE_DATE = "20261118"
SUPPLY_SOURCE_DATE = "20261109"
E2E_DATE = "2099-12-31"
E2E_DATE_DIR = "20991231"

CONTEXT_FILES = (
    "market.json",
    "sector.json",
    "capital.json",
    "news.json",
    "sentiment.json",
)

REDUCE_SYMBOL = "600519"
ALERT_SYMBOL = "000001"
HOLD_SYMBOL = "600036"

FIXED_PRICE = 10.0


@pytest.fixture()
def isolated_phase2_env(tmp_path, monkeypatch):
    """临时 DB + 临时归档目录 + 固定 cwd；任何路径都不污染真实数据。"""
    archive_dir = GOT_DAILY / E2E_DATE_DIR
    shutil.rmtree(archive_dir, ignore_errors=True)

    db_path = tmp_path / "node7_e2e.db"
    old_database_path = os.environ.get("DATABASE_PATH")
    old_shadow = os.environ.get("GOT_HOLDINGS_LLM_REVIEW_SHADOW")

    os.environ["DATABASE_PATH"] = str(db_path)
    os.environ["GOT_HOLDINGS_LLM_REVIEW_SHADOW"] = "0"
    monkeypatch.setenv("GOT_HOLDINGS_ONBOARDING_AGENT", "0")
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()

    # run_phase2 用相对路径 data/got_daily 读取；archive_phase2 用项目绝对路径写入。
    monkeypatch.chdir(REPO_ROOT)
    try:
        yield archive_dir, db_path, db
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        if old_database_path is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = old_database_path
        if old_shadow is None:
            os.environ.pop("GOT_HOLDINGS_LLM_REVIEW_SHADOW", None)
        else:
            os.environ["GOT_HOLDINGS_LLM_REVIEW_SHADOW"] = old_shadow
        shutil.rmtree(archive_dir, ignore_errors=True)
        for artifact in tmp_path.glob("node7_e2e.db*"):
            artifact.unlink(missing_ok=True)


def _prepare_e2e_archive(archive_dir: Path) -> None:
    """从真实归档复制最小上下文，注入三只持仓的 watch_alerts。"""
    source_dir = GOT_DAILY / SOURCE_DATE
    assert source_dir.is_dir(), f"缺少 E2E 数据源目录: {source_dir}"
    assert (GOT_DAILY / SUPPLY_SOURCE_DATE / "defensive_supply.json").is_file()

    archive_dir.mkdir(parents=True, exist_ok=False)
    for name in CONTEXT_FILES:
        shutil.copyfile(source_dir / name, archive_dir / name)

    unified = json.loads((source_dir / "unified.json").read_text(encoding="utf-8"))
    # 保留 20261118 的 actionable 板块；仅补 Node 6 v5 持仓红灯。
    unified["node6_v5_meta"] = {
        "status": "normal",
        "watch_alerts": [
            {
                "code": REDUCE_SYMBOL,
                "name": "贵州茅台",
                "level": "reduce",
                "sector_name": "白酒",
                "reasons": ["e2e_reduce_alert"],
            },
            {
                "code": ALERT_SYMBOL,
                "name": "平安银行",
                "level": "alert",
                "sector_name": "银行",
                "reasons": ["e2e_alert"],
            },
            {
                "code": HOLD_SYMBOL,
                "name": "招商银行",
                "level": "hold",
                "sector_name": "银行",
                "reasons": [],
            },
        ],
    }
    (archive_dir / "unified.json").write_text(
        json.dumps(unified, ensure_ascii=False),
        encoding="utf-8",
    )

    shutil.copyfile(
        GOT_DAILY / SUPPLY_SOURCE_DATE / "defensive_supply.json",
        archive_dir / "defensive_supply.json",
    )


def _portfolio_snapshot() -> dict:
    """100k 权益、90k 现金、小市值三持仓；reduce 持仓给足减半股数。"""
    positions = [
        {
            "symbol": REDUCE_SYMBOL,
            "name": "贵州茅台",
            "quantity": 1000,
            "avg_cost": FIXED_PRICE,
            "last_price": FIXED_PRICE,
            "unrealized_pnl_pct": 0.0,
            "market_value": 1000 * FIXED_PRICE,
        },
        {
            "symbol": ALERT_SYMBOL,
            "name": "平安银行",
            "quantity": 300,
            "avg_cost": FIXED_PRICE,
            "last_price": FIXED_PRICE,
            "unrealized_pnl_pct": 0.0,
            "market_value": 300 * FIXED_PRICE,
        },
        {
            "symbol": HOLD_SYMBOL,
            "name": "招商银行",
            "quantity": 300,
            "avg_cost": FIXED_PRICE,
            "last_price": FIXED_PRICE,
            "unrealized_pnl_pct": 0.0,
            "market_value": 300 * FIXED_PRICE,
        },
    ]
    return {
        "total_equity": 100000.0,
        "total_market_value": 16000.0,
        "total_cash": 90000.0,
        "accounts": [{"positions": positions}],
    }


def test_run_phase2_script_end_to_end(isolated_phase2_env, monkeypatch):
    archive_dir, _db_path, db = isolated_phase2_env
    _prepare_e2e_archive(archive_dir)

    from src.got.nodes.portfolio_decision import PortfolioDecisionNode

    monkeypatch.setattr(
        PortfolioDecisionNode,
        "_get_portfolio_snapshot",
        lambda self: _portfolio_snapshot(),
    )
    monkeypatch.setattr(
        PortfolioDecisionNode,
        "_get_realtime_price",
        lambda self, symbol: FIXED_PRICE,
    )

    from scripts import run_phase2

    old_argv = sys.argv[:]
    sys.argv = ["run_phase2.py", "--date", E2E_DATE]
    try:
        rc = run_phase2.main()
    finally:
        sys.argv[:] = old_argv

    assert rc == 0

    decision = json.loads(
        (archive_dir / "portfolio_decision.json").read_text(encoding="utf-8")
    )
    assert decision["status"] == "normal"
    assert decision["holdings_llm_review_shadow"]["enabled"] is False

    allocations = decision["allocation"]
    sells = [item for item in allocations if item["action"] == "sell"]
    reduce_sells = [item for item in sells if item["symbol"] == REDUCE_SYMBOL]
    assert len(reduce_sells) == 1
    assert reduce_sells[0]["quantity_delta"] == -500
    assert reduce_sells[0]["current_quantity"] == 1000
    assert reduce_sells[0]["target_quantity"] == 500

    # alert 只冻结加仓、hold 无红灯：两者都不得被卖出。
    sold_symbols = {item["symbol"] for item in sells}
    assert ALERT_SYMBOL not in sold_symbols
    assert HOLD_SYMBOL not in sold_symbols

    buys = [item for item in allocations if item["action"] == "buy"]
    assert buys, "actionable 板块 + 防御供数 + 现金应产出买入建议"
    held_symbols = {REDUCE_SYMBOL, ALERT_SYMBOL, HOLD_SYMBOL}
    for allocation in buys:
        assert allocation["symbol"] not in held_symbols
        assert allocation["target_quantity"] > 0
        assert allocation["target_quantity"] % 100 == 0
        assert allocation["target_value"] > 0

    with db.get_session() as session:
        rows = (
            session.query(TradePlanRecord)
            .filter(TradePlanRecord.plan_date == date(2099, 12, 31))
            .all()
        )
    assert rows, "Phase 2 装配结果必须写入 trade_plans"
    plan_keys = {(row.symbol, row.action) for row in rows}
    assert (REDUCE_SYMBOL, "sell") in plan_keys
    assert any(action == "buy" for _symbol, action in plan_keys)
    assert all(row.execution_status == "pending" for row in rows)

    for name in ("unified.json", "portfolio_decision.json", "trading_recommendations.md"):
        assert (archive_dir / name).is_file(), f"归档文件缺失: {name}"


def test_run_local_daily_parser_forwards_include_phase2(tmp_path, monkeypatch):
    from scripts import run_local_daily_got
    import src.got.orchestrator as orchestrator_module

    args = run_local_daily_got.build_parser().parse_args(
        ["--date", "2026-12-09", "--include-phase2"]
    )
    assert args.include_phase2 is True

    calls = {}

    class _FakeOrchestrator:
        def __init__(self, use_mock=False):
            calls["use_mock"] = use_mock

        async def run(self, check_date=None, phase1_only=True):
            calls["check_date"] = check_date
            calls["phase1_only"] = phase1_only
            return "phase1-done"

    monkeypatch.setattr(
        orchestrator_module,
        "GOTOrchestrator",
        _FakeOrchestrator,
    )

    result = run_local_daily_got._run_phase1(
        "2026-12-09",
        repo_root=tmp_path,
        phase1_only=False,
    )

    assert result == "phase1-done"
    assert calls["phase1_only"] is False
    assert calls["check_date"] == date(2026, 12, 9)
    assert calls["use_mock"] is False
