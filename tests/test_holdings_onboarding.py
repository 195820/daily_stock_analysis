# -*- coding: utf-8 -*-
"""Node 7 持仓入库建档 Agent 回归。

覆盖：
- 新仓建档落库（含 002009 归因 880703 人形机器人夹具与板块卡输入）；
- open 但主驱动板为空/旧别名（越界）补档，保留真实 entry_date 与原字段；
- 越界/LLM 异常/解析失败 fail-closed unknown_primary 且记录
  last_onboarding_attempt_date；
- 同日二次调用不重复调 LLM，次日可重试；
- manual_override 合法时最高优先且不调 LLM，非法时也不被覆写；
- 无 PIT 白名单 / 指标陈旧 / 无可用指标 fail-closed 不调 LLM；
- 数量 0 不建档，清仓关单沿用 close_orphan_theses。

全部离线：临时 DB、monkeypatch PIT 元数据与板块缓存路径、fake llm_call。
"""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.config import Config
from src.got.node7.holdings_onboarding import onboard_holdings
from src.got.node7.holdings_review import close_orphan_theses
from src.storage import DatabaseManager, HoldingThesisRecord

AS_OF = date(2026, 12, 18)


# 002009 天奇股份：人形机器人概念 + 工程机械叶行业；880999 为父级非叶行业（应被过滤）
# split_universe 以 industry_t.join.key 与 leaf_codes 比对（880447 的 join.key="640"）
BOARD_MEMBERS = {
    "880703": {
        "name": "人形机器人",
        "type": "concept",
        "codes": ["002009", "300001", "600001"],
    },
    "880447": {
        "name": "工程机械",
        "type": "industry_t",
        "join": {"key": "640"},
        "codes": ["002009", "600001"],
    },
    "880999": {
        "name": "父级行业",
        "type": "industry_t",
        "join": {"key": "999"},
        "codes": ["002009"],
    },
    "880534": {
        "name": "锂电池概念",
        "type": "concept",
        "codes": ["600002"],
    },
    "881001": {
        "name": "机器人执行器",
        "type": "concept",
        "codes": ["600001"],
    },
}
LEAF_CODES = {"640"}


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "onboarding.db"))
    monkeypatch.setenv("GOT_HOLDINGS_LLM_REVIEW_SHADOW", "0")
    monkeypatch.setenv("GOT_HOLDINGS_ONBOARDING_AGENT", "1")
    Config.reset_instance()
    DatabaseManager.reset_instance()
    db = DatabaseManager.get_instance()
    try:
        yield db
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


@pytest.fixture(autouse=True)
def _patch_pit(monkeypatch):
    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(
            members=copy.deepcopy(BOARD_MEMBERS),
            leaf_codes=set(LEAF_CODES),
        ),
    )


def _write_cache(tmp_path, *, end: date = AS_OF, board_codes=None) -> str:
    count = 80
    dates = [(end - timedelta(days=count - 1 - idx)).isoformat() for idx in range(count)]
    code_list = list(board_codes or ("880703", "880447", "880999", "880534", "881001"))
    payload = {}
    for idx, code in enumerate(code_list):
        daily = 0.002 + 0.0005 * (idx % 4)
        closes = [round(100.0 * ((1.0 + daily) ** i), 4) for i in range(count)]
        payload[code] = {
            "name": f"板块{code}",
            "dates": dates,
            "close": closes,
        }
    path = tmp_path / "board_ohlcv_cache.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _portfolio(symbol: str = "002009", *, quantity: float = 1000, avg_cost: float = 12.5, last_price: float = 13.8, name: str = "天奇股份"):
    return {
        "accounts": [
            {
                "positions": [
                    {
                        "symbol": symbol,
                        "name": name,
                        "quantity": quantity,
                        "avg_cost": avg_cost,
                        "last_price": last_price,
                    }
                ]
            }
        ]
    }


def _unified_context():
    return SimpleNamespace(
        confirmed_sectors=[
            SimpleNamespace(
                sector_code="880703",
                sector_name="人形机器人",
                classification="actionable",
                composite_score=88.0,
                capital_phase="confirming",
                capital_semantic_card="机器人订单兑现",
                tech_supply_card="放量突破",
            )
        ],
        holdings_intel=[],
        node6_v5_meta={"excluded": {}, "soft_downgrade": []},
    )


def _sector_context():
    return SimpleNamespace(
        defensive_supply={
            "sectors": {
                "880703": {
                    "name": "人形机器人",
                    "crowded_divergence": True,
                    "distribution_risk": 0.35,
                }
            }
        },
        features=[],
    )


def _capital_context():
    return SimpleNamespace(
        board_capital_state={
            "880703": SimpleNamespace(
                board_code="880703",
                board_name="人形机器人",
                capital_phase="confirming",
                semantic_card="资金确认",
            )
        }
    )


def _json_response(primary="880703", secondary=None, summary="人形机器人主驱动"):
    return json.dumps(
        {
            "primary_board_code": primary,
            "secondary_driver_codes": ["880447"] if secondary is None else secondary,
            "entry_thesis_summary": summary,
        },
        ensure_ascii=False,
    )


def _fake_llm(response, prompts):
    def _call(prompt, timeout_s=30.0):
        prompts.append(prompt)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(prompt)
        return response

    return _call


def _add_thesis(db, symbol="002009", **overrides):
    fields = dict(
        symbol=symbol,
        sector_name="旧板块",
        family_name="旧家族",
        entry_date=date(2026, 11, 3),
        entry_price=9.5,
        composite_at_entry=50.0,
        source="got_buy",
        lifecycle_state="intact",
        is_open=True,
    )
    fields.update(overrides)
    session = db.get_session()
    record = HoldingThesisRecord(**fields)
    session.add(record)
    session.commit()
    session.close()
    return record


def _rows(db):
    session = db.get_session()
    try:
        return session.query(HoldingThesisRecord).order_by(HoldingThesisRecord.id).all()
    finally:
        session.close()


def test_new_position_onboarding_persists_002009_primary(isolated_db, tmp_path):
    cache_path = _write_cache(tmp_path)
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        unified_context=_unified_context(),
        sector_context=_sector_context(),
        capital_context=_capital_context(),
        llm_call=_fake_llm(
            _json_response(
                primary="880703",
                secondary=["880447", "880447", "880703"],
                summary="人形机器人及工程机械双驱动",
            ),
            prompts,
        ),
        board_cache_path=cache_path,
    )

    assert stats["enabled"] is True
    assert stats["created"] == 1
    assert stats["updated"] == 0
    assert stats["onboarding_agent"] == 1
    assert stats["unknown_primary"] == 0
    assert stats["llm_calls"] == 1
    assert stats["errors"] == []
    assert len(prompts) == 1
    prompt = prompts[0]
    assert "880703" in prompt and "人形机器人" in prompt
    assert "机器人订单兑现" in prompt  # unified confirmed_sectors 卡片
    assert "资金确认" in prompt  # capital_context 语义卡
    assert "crowded_divergence" in prompt  # sector_context 拥挤字段

    rows = _rows(isolated_db)
    assert len(rows) == 1
    row = rows[0]
    assert row.symbol == "002009"
    assert row.primary_board_code == "880703"
    assert json.loads(row.secondary_driver_codes) == ["880447"]  # 去重 + 去 primary
    assert row.entry_date == AS_OF
    assert row.entry_price == pytest.approx(12.5)
    assert row.source == "holdings_onboarding"
    assert row.lifecycle_state == "intact"
    assert row.is_open is True
    assert row.sector_name == "人形机器人"
    assert row.family_name == "人形机器人"
    assert row.entry_thesis_summary == "人形机器人及工程机械双驱动"
    assert row.attribution_source == "onboarding_agent"
    assert row.last_onboarding_attempt_date == AS_OF
    assert row.manual_override is None
    assert row.primary_board_drift is None


def test_new_position_falls_back_to_last_price_when_avg_cost_missing(
    isolated_db, tmp_path
):
    cache_path = _write_cache(tmp_path)
    prompts = []
    onboard_holdings(
        _portfolio("002009", avg_cost=0.0, last_price=13.8),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), prompts),
        board_cache_path=cache_path,
    )
    row = _rows(isolated_db)[0]
    assert row.entry_price == pytest.approx(13.8)


@pytest.mark.parametrize("initial_primary", ["", "880999", "OLD_ALIAS"])
def test_existing_open_thesis_backfilled_preserving_entry_date(
    isolated_db, tmp_path, initial_primary
):
    _add_thesis(
        isolated_db,
        "002009",
        entry_date=date(2026, 11, 3),
        entry_price=9.5,
        sector_name="旧板块",
        family_name="旧家族",
        primary_board_code=initial_primary,
    )
    cache_path = _write_cache(tmp_path)
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(primary="880703"), prompts),
        board_cache_path=cache_path,
    )

    assert stats["created"] == 0
    assert stats["updated"] == 1
    assert stats["llm_calls"] == 1
    rows = _rows(isolated_db)
    assert len(rows) == 1
    row = rows[0]
    assert row.primary_board_code == "880703"
    assert json.loads(row.secondary_driver_codes) == ["880447"]
    assert row.entry_date == date(2026, 11, 3)  # 绝不覆写真实 entry_date
    assert row.entry_price == pytest.approx(9.5)
    assert row.sector_name == "旧板块"
    assert row.family_name == "旧家族"
    assert row.source == "got_buy"
    assert row.lifecycle_state == "intact"
    assert row.attribution_source == "onboarding_agent"
    assert row.last_onboarding_attempt_date == AS_OF
    assert row.entry_thesis_summary == "人形机器人主驱动"


@pytest.mark.parametrize(
    "case,response",
    [
        ("out_of_scope_primary", _json_response(primary="999999")),
        (
            "out_of_scope_secondary",
            _json_response(primary="880703", secondary=["999999"]),
        ),
        ("llm_exception", RuntimeError("gateway down")),
        ("parse_error", "not-a-json"),
        ("blank", "   "),
    ],
)
def test_invalid_agent_output_fails_closed_and_records_attempt_date(
    isolated_db, tmp_path, case, response
):
    cache_path = _write_cache(tmp_path)
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009", avg_cost=0.0, last_price=13.8),
        as_of=AS_OF,
        llm_call=_fake_llm(response, prompts),
        board_cache_path=cache_path,
    )

    assert stats["llm_calls"] == 1, case
    assert stats["unknown_primary"] == 1, case
    assert stats["onboarding_agent"] == 0, case
    row = _rows(isolated_db)[0]
    assert row.primary_board_code is None, case
    assert json.loads(row.secondary_driver_codes) == [], case
    assert row.attribution_source == "unknown_primary", case
    assert row.last_onboarding_attempt_date == AS_OF, case
    assert row.entry_date == AS_OF, case
    assert row.entry_price == pytest.approx(13.8), case
    assert row.source == "holdings_onboarding", case
    assert row.is_open is True, case


def test_same_day_second_call_skips_llm_and_next_day_retries(
    isolated_db, tmp_path
):
    cache_path = _write_cache(tmp_path)
    first_prompts = []
    first_stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(RuntimeError("boom"), first_prompts),
        board_cache_path=cache_path,
    )
    assert first_stats["unknown_primary"] == 1
    assert len(first_prompts) == 1
    row = _rows(isolated_db)[0]
    assert row.primary_board_code is None
    assert row.last_onboarding_attempt_date == AS_OF

    second_prompts = []
    second_stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), second_prompts),
        board_cache_path=cache_path,
    )
    assert second_prompts == []  # 同日不重复调 LLM
    assert second_stats["llm_calls"] == 0
    assert second_stats["same_day_skipped"] == 1
    row = _rows(isolated_db)[0]
    assert row.primary_board_code is None
    assert row.last_onboarding_attempt_date == AS_OF

    next_day = AS_OF + timedelta(days=1)
    third_prompts = []
    third_stats = onboard_holdings(
        _portfolio("002009"),
        as_of=next_day,
        llm_call=_fake_llm(_json_response(primary="880703"), third_prompts),
        board_cache_path=cache_path,
    )
    assert len(third_prompts) == 1
    assert third_stats["llm_calls"] == 1
    assert third_stats["updated"] == 1
    row = _rows(isolated_db)[0]
    assert row.primary_board_code == "880703"
    assert row.last_onboarding_attempt_date == next_day
    assert row.attribution_source == "onboarding_agent"


def test_manual_override_highest_priority_no_llm_and_never_overwritten(
    isolated_db, tmp_path
):
    _add_thesis(
        isolated_db,
        "002009",
        entry_date=date(2026, 11, 3),
        primary_board_code="",
        manual_override="880703",
    )
    _add_thesis(
        isolated_db,
        "600001",
        entry_date=date(2026, 11, 4),
        primary_board_code="",
        manual_override="999999",  # 越界覆写无效但列值永不覆写
    )
    cache_path = _write_cache(tmp_path)
    prompts = []
    stats = onboard_holdings(
        {
            "accounts": [
                {
                    "positions": [
                        {"symbol": "002009", "name": "天奇股份", "quantity": 1000, "avg_cost": 10.0, "last_price": 11.0},
                        {"symbol": "600001", "name": "持仓甲", "quantity": 500, "avg_cost": 20.0, "last_price": 21.0},
                    ]
                }
            ]
        },
        as_of=AS_OF,
        llm_call=_fake_llm(
            _json_response(primary="881001", secondary=[], summary="机器人执行器驱动"),
            prompts,
        ),
        board_cache_path=cache_path,
    )

    # 两个持仓触发，但仅非法 manual_override 的 600001 调用 LLM
    assert stats["manual_override"] == 1
    assert stats["onboarding_agent"] == 1
    assert stats["llm_calls"] == 1
    assert len(prompts) == 1
    assert "600001" in prompts[0]
    assert "002009" not in prompts[0]  # 合法 manual_override 不调 LLM

    session = isolated_db.get_session()
    try:
        rows = {
            row.symbol: row
            for row in session.query(HoldingThesisRecord).all()
        }
    finally:
        session.close()
    override_row = rows["002009"]
    assert override_row.primary_board_code == "880703"
    assert override_row.sector_name == "人形机器人"
    assert override_row.manual_override == "880703"
    assert override_row.attribution_source == "manual_override"
    assert override_row.last_onboarding_attempt_date == AS_OF
    assert override_row.entry_date == date(2026, 11, 3)

    fallback_row = rows["600001"]
    assert fallback_row.primary_board_code == "881001"
    assert fallback_row.manual_override == "999999"  # 非法覆写列值不被覆盖
    assert fallback_row.attribution_source == "onboarding_agent"
    assert fallback_row.entry_date == date(2026, 11, 4)


def test_stale_metrics_fails_closed_without_llm(isolated_db, tmp_path):
    stale_end = AS_OF - timedelta(days=20)
    cache_path = _write_cache(tmp_path, end=stale_end)
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), prompts),
        board_cache_path=cache_path,
    )

    assert stats["llm_calls"] == 0
    assert prompts == []
    assert stats["unknown_primary"] == 1
    row = _rows(isolated_db)[0]
    assert row.primary_board_code is None
    assert row.attribution_source == "unknown_primary"
    assert row.last_onboarding_attempt_date == AS_OF


def test_missing_pit_whitelist_fails_closed_without_llm(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.got.node2.sector_tiers.load_tier_metadata",
        lambda as_of=None, **kwargs: SimpleNamespace(members={}, leaf_codes=set()),
    )
    cache_path = _write_cache(tmp_path)
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), prompts),
        board_cache_path=cache_path,
    )

    assert stats["llm_calls"] == 0
    assert prompts == []
    assert stats["unknown_primary"] == 1
    row = _rows(isolated_db)[0]
    assert row.primary_board_code is None
    assert row.attribution_source == "unknown_primary"
    assert row.last_onboarding_attempt_date == AS_OF


def test_no_usable_metrics_fails_closed_without_llm(isolated_db, tmp_path):
    # 缓存里只有其他板块，无 002009 候选板块指标 → 无可用指标 fail-closed
    cache_path = _write_cache(tmp_path, board_codes=["880534"])
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), prompts),
        board_cache_path=cache_path,
    )

    assert stats["llm_calls"] == 0
    assert prompts == []
    assert stats["unknown_primary"] == 1
    assert _rows(isolated_db)[0].primary_board_code is None


def test_zero_quantity_not_onboarded_and_close_orphan_theses_reused(
    isolated_db, tmp_path
):
    _add_thesis(isolated_db, "002009")
    cache_path = _write_cache(tmp_path)

    closed = close_orphan_theses(set(), AS_OF)
    assert closed["closed"] == 1

    prompts = []
    stats = onboard_holdings(
        _portfolio("002009", quantity=0),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), prompts),
        board_cache_path=cache_path,
    )

    assert stats["created"] == 0
    assert stats["updated"] == 0
    assert stats["attempted"] == 0
    assert stats["llm_calls"] == 0
    assert prompts == []
    rows = _rows(isolated_db)
    assert len(rows) == 1  # 不新建记录
    assert rows[0].is_open is False
    assert rows[0].lifecycle_state == "closed"


def test_env_switch_off_disables_onboarding(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("GOT_HOLDINGS_ONBOARDING_AGENT", "0")
    prompts = []
    stats = onboard_holdings(
        _portfolio("002009"),
        as_of=AS_OF,
        llm_call=_fake_llm(_json_response(), prompts),
        board_cache_path=_write_cache(tmp_path),
    )
    assert stats["enabled"] is False
    assert stats["created"] == 0
    assert stats["llm_calls"] == 0
    assert _rows(isolated_db) == []
