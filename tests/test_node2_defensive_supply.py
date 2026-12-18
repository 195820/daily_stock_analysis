# -*- coding: utf-8 -*-
"""Node 2 v5_defensive 供数模块单测（确定性合成面板，无网络/无真实文件依赖）。

覆盖：
* 三分类边界（健康股 <3 -> veto_shell、底部 30% -> dormant、其余 active_core）；
* PIT 流通市值加权的派发占比；
* 冰点宏观规则、涨停/跌停计数与四舍五入口径；
* 13:30 截断篡改：追加未来行后重建同一日，``max|Δ| = 0``；
* 快照 JSON-safe 读写（NaN/inf -> None）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd
import pytest

from src.got.node2.defensive_supply import (
    DefensiveSupply,
    _detect_panel_trading_gaps,
    _fill_float_shares_from_xdxr,
    build_defensive_supply,
    build_macro_context_readonly,
    build_sector_supply_table,
    build_stock_hygiene,
    build_supply_for_date,
    compute_board_position_ma60,
    compute_daily_vol_surge_proxy,
    load_board_members,
    load_supply_snapshot,
    prepare_panel,
    save_supply_snapshot,
)

DATES = [day.strftime("%Y-%m-%d") for day in pd.bdate_range("2026-08-21", periods=60)]
AS_OF = DATES[-1]

BOARD_MEMBERS = {
    "880001": {
        "name": "甲板块",
        "type": "industry_t",
        "codes": ["000001", "000002", "000003"],
    },
    "880002": {
        "name": "乙板块",
        "type": "concept_t",
        "codes": ["000003", "000004", "000005"],
    },
    "880003": {
        "name": "丙板块",
        "type": "concept_t",
        "codes": ["000006"],
    },
}

# 冻结的截面读数：价值在于可手算排序，不依赖随机数。
_PROFILE = {
    "000001": {
        "name": "股票一",
        "vol": 0.012,
        "abn": 0.5,
        "neg": -0.01,
        "shares": 1.0e9,
        "base_amount": 200.0e6,
        "final_amount": 200.0e6,
        "final_close": 10.0,
        "listed_days": 500.0,
        "is_st": False,
    },
    "000002": {
        "name": "股票二",
        "vol": 0.020,
        "abn": 1.0,
        "neg": 0.01,
        "shares": 1.0e9,
        "base_amount": 200.0e6,
        "final_amount": 200.0e6,
        "final_close": 10.0,
        "listed_days": 500.0,
        "is_st": False,
    },
    "000003": {
        "name": "股票三",
        "vol": 0.005,
        "abn": 3.5,
        "neg": 0.06,
        "shares": 10.0e9,
        "base_amount": 200.0e6,
        "final_amount": 200.0e6,
        "final_close": 11.0,
        "listed_days": 500.0,
        "is_st": False,
    },
    "000004": {
        "name": "股票四",
        "vol": 0.015,
        "abn": 3.0,
        "neg": 0.05,
        "shares": 1.0e9,
        "base_amount": 120.0e6,
        "final_amount": 5.0e6,
        "final_close": 9.0,
        "listed_days": 500.0,
        "is_st": False,
    },
    "000005": {
        "name": "股票五",
        "vol": 0.010,
        "abn": 2.0,
        "neg": 0.00,
        "shares": 1.0e9,
        "base_amount": 120.0e6,
        "final_amount": 5.0e6,
        "final_close": 10.0,
        "listed_days": 500.0,
        "is_st": False,
    },
    "000006": {
        "name": "ST丙股",
        "vol": 0.080,
        "abn": 0.5,
        "neg": 0.04,
        "shares": 0.5e9,
        "base_amount": 10.0e6,
        "final_amount": 10.0e6,
        "final_close": 10.0,
        "listed_days": 30.0,
        "is_st": True,
    },
}


def _make_panel(dates: list[str] = DATES, *, absurd_future: bool = False) -> pd.DataFrame:
    """构造 6 股 / 60 交易日的确定性面板（最后一天含涨停/跌停）。"""
    rows: list[dict] = []
    for day in dates:
        for code, profile in _PROFILE.items():
            is_final = day == AS_OF and not absurd_future
            close = profile["final_close"] if is_final else 10.0
            amount = profile["final_amount"] if is_final else profile["base_amount"]
            rows.append(
                {
                    "trade_date": day,
                    "code": code,
                    "name": profile["name"],
                    "close": close,
                    "amount": amount,
                    "turnover": 1.0,
                    # neg_vol_surge_ret_15d 由 -vol_surge_ret_15d 计算
                    "vol_surge_ret_15d": -profile["neg"],
                    # 冻结异常换手比，便于校验截面 midrank 排序
                    "abn_turn_5_60": profile["abn"],
                    "vol_20d": profile["vol"],
                    "float_shares": profile["shares"],
                    "listed_days": profile["listed_days"],
                    "is_st": profile["is_st"],
                    "is_suspended": False,
                    "eligible": True,
                    "ret_1330": 0.0,
                }
            )
    return pd.DataFrame(rows)


def _future_panel(panel: pd.DataFrame, days: int = 5) -> pd.DataFrame:
    """追加 D+1..D+5 的荒谬未来行，用于篡改测试。"""
    future_dates = [
        day.strftime("%Y-%m-%d")
        for day in pd.bdate_range(pd.Timestamp(DATES[-1]) + pd.Timedelta(days=1), periods=days)
    ]
    future_rows: list[dict] = []
    for day in future_dates:
        for code in _PROFILE:
            future_rows.append(
                {
                    "trade_date": day,
                    "code": code,
                    "name": f"{code}-FUTURE",
                    "close": 9999.0,
                    "amount": 1.0e18,
                    "turnover": 999.0,
                    "vol_surge_ret_15d": -9.0,
                    "abn_turn_5_60": 999.0,
                    "vol_20d": 9.0,
                    "float_shares": 1.0e18,
                    "listed_days": 1.0,
                    "is_st": True,
                    "is_suspended": True,
                    "eligible": False,
                    "ret_1330": 0.99,
                }
            )
    return pd.concat([panel, pd.DataFrame(future_rows)], ignore_index=True)


def _max_abs_delta(left, right) -> float:
    """嵌套结构最大绝对差；结构不一致返回 inf。"""
    if isinstance(left, dict) and isinstance(right, dict):
        if set(left) != set(right):
            return math.inf
        return max((_max_abs_delta(left[key], right[key]) for key in left), default=0.0)
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return math.inf
        return max((_max_abs_delta(a, b) for a, b in zip(left, right)), default=0.0)
    if isinstance(left, bool) or isinstance(right, bool):
        return 0.0 if left == right else math.inf
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right))
    return 0.0 if left == right else math.inf


@pytest.fixture(scope="module")
def supply():
    return build_supply_for_date(_make_panel(), BOARD_MEMBERS, AS_OF, history_days=60)


def test_stock_hygiene_filters_and_ranks(supply) -> None:
    stocks = supply.stocks
    assert len(stocks) == 6
    assert stocks["000003"]["pct_abn_turn"] == pytest.approx(1.0)
    assert stocks["000003"]["pct_neg_surge"] == pytest.approx(1.0)
    assert stocks["000004"]["pct_abn_turn"] == pytest.approx(0.8)
    assert stocks["000004"]["pct_neg_surge"] == pytest.approx(0.8)
    assert stocks["000003"]["veto_score"] == pytest.approx(0.50)
    assert stocks["000004"]["veto_score"] == pytest.approx(0.70)

    # ST + 上市不足 60 日 + 20 日均额不足 1 亿 -> 三条硬过滤
    assert stocks["000006"]["is_st"] is True
    assert stocks["000006"]["is_healthy_tradeable"] is False
    assert set(stocks["000006"]["hard_filter_reasons"]) >= {
        "is_st",
        "listed_days_lt_60",
        "avg_amt_20d_lt_1e8",
    }
    assert stocks["000004"]["hard_filter_reasons"] == []
    assert stocks["000004"]["is_healthy_tradeable"] is True
    assert stocks["000003"]["is_healthy_tradeable"] is True


def test_close_1330_alias_feeds_valid_close_and_tiers() -> None:
    """v7 面板只有 close_1330；缺 close 时不得把全部板块判成 veto_shell。"""
    panel = _make_panel().rename(columns={"close": "close_1330", "amount": "morning_amount"})
    hygiene = build_stock_hygiene(panel, as_of=AS_OF)
    assert hygiene["close"].notna().all()
    sectors = build_sector_supply_table(hygiene, BOARD_MEMBERS, as_of=AS_OF)
    assert sectors["880001"]["valid_close_count"] == 3
    assert sectors["880001"]["tier"] != "veto_shell"


def test_sector_tiers_and_distribution(supply) -> None:
    sectors = supply.sectors
    # 甲：3 只健康成分股 -> active_core
    assert sectors["880001"]["healthy_tradeable_count"] == 3
    assert sectors["880001"]["tier"] == "active_core"
    # 乙：3 只健康但成交占比落入非空壳板块后 30% -> dormant
    assert sectors["880002"]["tier"] == "dormant"
    # 丙：仅 1 只成分股且不健康 -> veto_shell
    assert sectors["880003"]["tier"] == "veto_shell"
    assert sectors["880003"]["healthy_tradeable_count"] == 0
    assert "healthy_lt_3" in sectors["880003"]["hard_reasons"]

    # 乙板块派发：成分股 3 = 110e9，4 = 9e9；分母 3+4+5 = 129e9
    expected_risk = 119.0e9 / 129.0e9
    assert sectors["880002"]["distribution_risk"] == pytest.approx(
        expected_risk, abs=6e-5
    )
    assert sectors["880002"]["distribution_risk_weighted"] == sectors["880002"][
        "distribution_risk"
    ]
    assert sectors["880002"]["distribution_risk_basis"] == "observed"
    assert sectors["880002"]["soft_downgrade"] is True
    assert "distribution_risk" in sectors["880002"]["semantic_reasons"]
    assert sectors["880001"]["distribution_risk"] == pytest.approx(
        110.0e9 / 130.0e9, abs=6e-5
    )


def test_rounding_and_semantic_card(supply) -> None:
    for row in supply.sectors.values():
        assert row["turnover_share"] == round(row["turnover_share"], 6)
        assert row["turnover_share_20d"] == round(row["turnover_share_20d"], 6)
        assert row["distribution_risk"] == round(row["distribution_risk"], 4)
        if row["turnover_share_pct60"] is not None:
            assert row["turnover_share_pct60"] == round(
                row["turnover_share_pct60"], 4
            )
        assert row["semantic_card"].startswith(f"状态:{row['tier']} | 位置:MA60")
    card = supply.sectors["880001"]["semantic_card"]
    assert "健康股:3/3" in card
    assert "派发占比:85%(警戒)" in card
    assert "资金:" not in card
    assert supply.sectors["880001"]["turnover_share_history_days"] == 20


def test_macro_ice_point(supply) -> None:
    macro = supply.macro
    assert macro["readonly_context_only"] is True
    assert macro["above_ma20_ratio"] == pytest.approx(1.0 / 6.0, abs=1e-4)
    assert macro["amount_pct60"] == 0.0
    assert macro["ice_point"] is True
    assert macro["allow_zero_actionable"] is True
    assert macro["limit_up_count"] == 1
    assert macro["limit_down_count"] == 1
    assert macro["limit_up_down_ratio"] == pytest.approx(1.0)
    assert macro["breadth"] == pytest.approx(1.0 / 6.0, abs=1e-4)


def test_crowded_divergence_not_emitted_and_capital_missing() -> None:
    """拥挤背离归 Node 6：供给侧即使拿到 flow_metrics 也不得产出该信号。"""
    stocks = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 1.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": 0.50,
            "pct_neg_surge": 0.50,
        }
        for code in ("000001", "000002", "000003")
    }
    history = {"880001": {day: 0.01 for day in DATES[:-1]}}
    table = build_sector_supply_table(
        stocks,
        BOARD_MEMBERS,
        as_of=AS_OF,
        flow_metrics={"880001": {"zscore_20d": -1.0, "streak_days": 3}},
        board_flow_history=history,
        board_position={"880001": {"ma60_bias_pct": 0.52}},
    )
    row = table["880001"]
    assert row["capital_missing"] is False
    assert row["zscore_20d"] == pytest.approx(-1.0)
    assert row["streak_days"] == 3
    assert row["distribution_risk"] == pytest.approx(0.0)
    assert row["turnover_share_pct60"] == pytest.approx(1.0)
    # 份额高位 + zscore 为负也不产出拥挤：唯一 owner 是 Node 6。
    assert row["crowded_divergence"] is None
    assert row["soft_downgrade"] is False
    assert "crowded_divergence" not in row["semantic_reasons"]
    assert "位置:MA60中位(P52)" in row["semantic_card"]
    assert "资金:" not in row["semantic_card"]

    # 无 flow_metrics 时全市场 capital_missing=True，但不硬否决。
    table_none = build_sector_supply_table(
        stocks, BOARD_MEMBERS, as_of=AS_OF, flow_metrics=None
    )
    assert all(item["capital_missing"] for item in table_none.values())
    assert table_none["880002"]["crowded_divergence"] is None
    assert all(item["crowded_divergence"] is None for item in table_none.values())


def test_prepare_panel_adds_columns_without_mutating() -> None:
    dates = [day.strftime("%Y-%m-%d") for day in pd.bdate_range("2026-01-05", periods=65)]
    rows = []
    for day in dates:
        rows.append(
            {
                "trade_date": day,
                "code": "000001",
                "close": 10.0,
                "amount": 200_000_000.0,
                "turnover": 2.0,
                "vol_surge_ret_15d": 0.02,
            }
        )
    panel = pd.DataFrame(rows)
    before = list(panel.columns)
    prepared = prepare_panel(panel)

    assert list(panel.columns) == before
    assert prepared["trade_date"].is_monotonic_increasing
    last = prepared.iloc[-1]
    assert last["avg_amt_20d"] == pytest.approx(200_000_000.0)
    assert last["abn_turn_5_60"] == pytest.approx(1.0)
    assert last["neg_vol_surge_ret_15d"] == pytest.approx(-0.02)
    assert last["limit_pct"] == pytest.approx(0.10)
    assert prepared["vol_20d"].iloc[-1] == pytest.approx(0.0)


def test_prepare_panel_masks_non_positive_close_and_resume_gap() -> None:
    dates = [
        day.strftime("%Y-%m-%d") for day in pd.bdate_range("2026-11-02", periods=15)
    ]
    rows = []
    for index, day in enumerate(dates):
        close = 10.0
        if index == 12:
            close = 0.0
        elif index >= 13:
            close = 11.0
        rows.append(
            {
                "trade_date": day,
                "code": "000001",
                "close": close,
                "ret_1330": -1.0 if close == 0.0 else 0.0,
                "amount": 200_000_000.0,
                "turnover": 2.0,
            }
        )
    prepared = prepare_panel(pd.DataFrame(rows))
    zero_row = prepared.loc[prepared["trade_date"] == dates[12]].iloc[0]
    assert pd.isna(zero_row["close"])
    assert pd.isna(zero_row["ret_1330"])
    vol = prepared["vol_20d"].dropna()
    assert all(not math.isinf(float(value)) for value in vol.to_numpy())
    assert math.isfinite(float(prepared["vol_20d"].iloc[-1]))


def test_limit_pct_inference() -> None:
    panel = pd.DataFrame(
        [
            {"trade_date": "2026-11-17", "code": code, "close": 10.0}
            for code in ("000001", "688001", "830001")
        ]
        + [
            {
                "trade_date": "2026-11-17",
                "code": "000002",
                "close": 10.0,
                "is_st": True,
            }
        ]
    )
    prepared = prepare_panel(panel).set_index("code")
    assert prepared.loc["000001", "limit_pct"] == pytest.approx(0.10)
    assert prepared.loc["688001", "limit_pct"] == pytest.approx(0.20)
    assert prepared.loc["830001", "limit_pct"] == pytest.approx(0.30)
    assert prepared.loc["000002", "limit_pct"] == pytest.approx(0.05)


def test_snapshot_json_safe_roundtrip(tmp_path, supply) -> None:
    broken = DefensiveSupply(
        as_of=supply.as_of,
        stocks={key: dict(value) for key, value in supply.stocks.items()},
        sectors=supply.sectors,
        macro=dict(supply.macro),
        meta=supply.meta,
    )
    broken.stocks["000001"]["pct_vol_20d"] = float("nan")
    broken.stocks["000001"]["veto_score"] = float("inf")
    broken.macro["amount_pct60"] = float("-inf")

    directory = tmp_path / "defensive_supply"
    path = save_supply_snapshot(broken, directory)
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    assert raw["stocks"]["000001"]["pct_vol_20d"] is None
    assert raw["stocks"]["000001"]["veto_score"] is None
    assert raw["macro"]["amount_pct60"] is None

    loaded = load_supply_snapshot(AS_OF, base_dir=directory)
    assert loaded is not None
    assert loaded.stocks["000001"]["pct_vol_20d"] is None
    assert loaded.macro["amount_pct60"] is None
    assert load_supply_snapshot("1999-01-01", base_dir=directory) is None


def test_load_board_members(tmp_path) -> None:
    path = tmp_path / "boards.json"
    path.write_text(
        json.dumps(
            {
                "boards": {
                    "880901": {
                        "name": "测试板块",
                        "type": "concept_t",
                        "codes": ["000001", "000002"],
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    loaded = load_board_members(path)
    assert loaded == {
        "880901": {
            "name": "测试板块",
            "codes": ["000001", "000002"],
            "type": "concept_t",
        }
    }


def test_future_rows_do_not_change_past_snapshot(supply) -> None:
    panel = _make_panel()
    tampered = _future_panel(panel)
    rebuilt = build_supply_for_date(tampered, BOARD_MEMBERS, AS_OF, history_days=60)

    left = supply.to_dict()
    right = rebuilt.to_dict()
    assert left == right
    assert _max_abs_delta(left, right) == 0.0
    # 未来行确实存在于输入中，但不得影响 D 日快照。
    assert tampered["trade_date"].max() > AS_OF
    assert len(tampered) > len(panel)


def test_build_defensive_supply_directly_slices_future() -> None:
    panel = _make_panel()
    tampered = _future_panel(panel)
    base = build_defensive_supply(panel, BOARD_MEMBERS, as_of=AS_OF, history_days=60)
    rebuilt = build_defensive_supply(
        tampered, BOARD_MEMBERS, as_of=AS_OF, history_days=60
    )
    assert base.to_dict() == rebuilt.to_dict()
    assert _max_abs_delta(base.to_dict(), rebuilt.to_dict()) == 0.0


def test_macro_on_empty_panel_is_safe() -> None:
    panel = _make_panel()
    macro = build_macro_context_readonly(panel.iloc[0:0], as_of=AS_OF)
    assert macro["readonly_context_only"] is True
    assert macro["ice_point"] is False
    assert "empty_panel" in macro["notes"]


def _xdxr_panel() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "trade_date": AS_OF,
                "code": "000001",
                "name": "股票一",
                "close": 10.0,
                "amount": 200_000_000.0,
                "morning_volume": 50_000_000.0,
            },
            {
                "trade_date": AS_OF,
                "code": "920001",
                "name": "北交所虚拟",
                "close": 10.0,
                "amount": 100_000_000.0,
                "morning_volume": 10_000_000.0,
            },
        ]
    )


def _xdxr_payload() -> dict:
    return {
        "codes": {
            "000001": {
                "xdxr": [
                    {
                        "year": 2026,
                        "month": 11,
                        "day": 9,
                        "category": 5,
                        "panhouliutong": 100_000.0,  # 万股 -> 1e9 股
                    },
                    {
                        "year": 2026,
                        "month": 11,
                        "day": 12,
                        "category": 1,
                        "panhouliutong": None,
                    },
                ]
            }
        }
    }


def test_xdxr_float_shares_fallback_and_turnover(tmp_path) -> None:
    path = tmp_path / "xdxr.json"
    path.write_text(json.dumps(_xdxr_payload()), encoding="utf-8")
    panel = _xdxr_panel()
    filled, basis = _fill_float_shares_from_xdxr(
        panel, as_of=AS_OF, xdxr_path=path
    )
    row = filled.set_index("code").loc["000001"]
    assert row["float_shares"] == pytest.approx(1.0e9)
    assert row["turnover"] == pytest.approx(50_000_000.0 / 1.0e9)
    assert basis == {"000001": "xdxr", "920001": "missing"}

    hygiene = build_stock_hygiene(panel, as_of=AS_OF, xdxr_path=path).set_index("code")
    assert hygiene.loc["000001", "float_mv"] == pytest.approx(1.0e10)
    assert hygiene.loc["000001", "float_shares_basis"] == "xdxr"
    # 未覆盖标的（北交所 920）显式保持 None，不得伪造流通市值。
    assert pd.isna(hygiene.loc["920001", "float_mv"])
    assert hygiene.loc["920001", "float_shares_basis"] == "missing"


def test_snapshot_float_shares_basis() -> None:
    hygiene = build_stock_hygiene(_make_panel(), as_of=AS_OF).set_index("code")
    assert set(hygiene["float_shares_basis"]) == {"snapshot"}


def test_missing_pct_inputs_render_explicit_na() -> None:
    hygiene = build_stock_hygiene(_make_panel(), as_of=AS_OF)
    partial = hygiene.copy()
    partial.loc[partial["code"] == "000004", "pct_neg_surge"] = None
    table = build_sector_supply_table(partial, BOARD_MEMBERS, as_of=AS_OF)
    row = table["880002"]
    assert row["distribution_risk"] is None
    assert row["distribution_risk_weighted"] is None
    assert row["distribution_risk_basis"] == "partial"
    assert "distribution_risk" not in row["semantic_reasons"]
    assert "派发占比:NA(缺失)" in row["semantic_card"]
    assert "0%(" not in row["semantic_card"]

    missing = hygiene.copy()
    missing.loc[
        missing["code"].isin(["000001", "000002", "000003"]), "pct_abn_turn"
    ] = None
    table = build_sector_supply_table(missing, BOARD_MEMBERS, as_of=AS_OF)
    row = table["880001"]
    assert row["distribution_risk"] is None
    assert row["distribution_risk_basis"] == "missing"
    assert row["soft_downgrade"] is False
    assert "派发占比:NA(缺失)" in row["semantic_card"]

    zero_denominator = hygiene.copy()
    zero_denominator.loc[zero_denominator["code"] == "000006", "float_mv"] = None
    table = build_sector_supply_table(zero_denominator, BOARD_MEMBERS, as_of=AS_OF)
    row = table["880003"]
    assert row["distribution_risk"] is None
    assert row["distribution_risk_basis"] == "missing"
    assert "派发占比:NA(缺失)" in row["semantic_card"]


def test_distribution_risk_coverage_observed_excludes_missing_mv() -> None:
    """大板块覆盖 >=85% 且覆盖家数 >=5：缺失成分不进分母，仍产出 observed。"""
    codes = [f"0001{index:02d}" for index in range(10)]
    stocks = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 10.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": 0.20,
            "pct_neg_surge": 0.20,
        }
        for code in codes
    }
    for code in codes[:4]:
        stocks[code]["pct_abn_turn"] = 0.90
        stocks[code]["pct_neg_surge"] = 0.90
    # 唯一缺失成分市值 5e9：分母 95e9、已覆盖 90e9，覆盖率 94.7%。
    stocks[codes[-1]]["float_mv"] = 5.0e9
    stocks[codes[-1]]["pct_abn_turn"] = None
    stocks[codes[-1]]["pct_neg_surge"] = None
    members = {
        "881001": {"name": "覆盖板块", "type": "concept_t", "codes": codes}
    }
    row = build_sector_supply_table(stocks, members, as_of=AS_OF)["881001"]
    expected = 40.0e9 / 90.0e9
    assert row["distribution_risk"] == pytest.approx(expected, abs=6e-5)
    assert row["distribution_risk"] != pytest.approx(40.0e9 / 95.0e9, abs=1e-4)
    assert row["distribution_risk_weighted"] == row["distribution_risk"]
    assert row["distribution_risk_basis"] == "observed"
    assert row["soft_downgrade"] is True
    assert "distribution_risk" in row["semantic_reasons"]


def test_distribution_risk_coverage_or_count_below_threshold_is_partial() -> None:
    codes = [f"0002{index:02d}" for index in range(10)]
    stocks = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 10.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": 0.90,
            "pct_neg_surge": 0.90,
        }
        for code in codes
    }
    # 覆盖 8 家 80e9，缺失 2 家各 20e9：覆盖率 66.7% < 85%。
    for code in codes[8:]:
        stocks[code]["float_mv"] = 20.0e9
        stocks[code]["pct_neg_surge"] = None
    members = {
        "882001": {"name": "低覆盖板块", "type": "concept_t", "codes": codes}
    }
    row = build_sector_supply_table(stocks, members, as_of=AS_OF)["882001"]
    assert row["distribution_risk"] is None
    assert row["distribution_risk_weighted"] is None
    assert row["distribution_risk_basis"] == "partial"
    assert row["soft_downgrade"] is False
    assert "distribution_risk" not in row["semantic_reasons"]
    assert "派发占比:NA(缺失)" in row["semantic_card"]
    assert "0%(" not in row["semantic_card"]

    # 覆盖率 93%（40e9/43e9）但仅覆盖 4 家 < min(5, 10)，仍显式 partial。
    count_stocks = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 10.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": 0.90,
            "pct_neg_surge": 0.90,
        }
        for code in codes
    }
    for code in codes[4:]:
        count_stocks[code]["float_mv"] = 0.5e9
        count_stocks[code]["pct_neg_surge"] = None
    count_members = {
        "882002": {"name": "少数覆盖板块", "type": "concept_t", "codes": codes}
    }
    count_row = build_sector_supply_table(
        count_stocks, count_members, as_of=AS_OF
    )["882002"]
    assert count_row["distribution_risk"] is None
    assert count_row["distribution_risk_basis"] == "partial"


def test_distribution_risk_missing_when_no_covered_and_tiny_board_observed() -> None:
    codes = [f"0003{index:02d}" for index in range(6)]
    no_covered = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 10.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": None,
            "pct_neg_surge": None,
        }
        for code in codes
    }
    members = {
        "883001": {"name": "无覆盖板块", "type": "concept_t", "codes": codes}
    }
    row = build_sector_supply_table(no_covered, members, as_of=AS_OF)["883001"]
    assert row["distribution_risk"] is None
    assert row["distribution_risk_weighted"] is None
    assert row["distribution_risk_basis"] == "missing"
    assert row["soft_downgrade"] is False
    assert "派发占比:NA(缺失)" in row["semantic_card"]
    assert "0%(" not in row["semantic_card"]

    # 小样本板块（2 家 < 5）全员覆盖时仍可观测，risk 用 covered_mv 作分母。
    tiny_codes = ["000401", "000402"]
    tiny_stocks = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 10.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": 0.90,
            "pct_neg_surge": 0.90,
        }
        for code in tiny_codes
    }
    tiny_stocks["000402"]["pct_abn_turn"] = 0.20
    tiny_stocks["000402"]["pct_neg_surge"] = 0.20
    tiny_members = {
        "883002": {"name": "小样本板块", "type": "concept_t", "codes": tiny_codes}
    }
    tiny_row = build_sector_supply_table(
        tiny_stocks, tiny_members, as_of=AS_OF
    )["883002"]
    assert tiny_row["distribution_risk"] == pytest.approx(0.5, abs=1e-4)
    assert tiny_row["distribution_risk_basis"] == "observed"
    assert tiny_row["soft_downgrade"] is True

    # 小样本板块部分覆盖仍未达 min(5, n_members)，显式 partial。
    tiny_partial = {
        code: dict(record) for code, record in tiny_stocks.items()
    }
    tiny_partial["000402"]["pct_abn_turn"] = None
    tiny_partial_row = build_sector_supply_table(
        tiny_partial, tiny_members, as_of=AS_OF
    )["883002"]
    assert tiny_partial_row["distribution_risk"] is None
    assert tiny_partial_row["distribution_risk_basis"] == "partial"


def _proxy_panel() -> pd.DataFrame:
    dates = [
        day.strftime("%Y-%m-%d")
        for day in pd.bdate_range(end="2026-12-09", periods=15)
    ]
    rows: list[dict] = []
    for index, day in enumerate(dates):
        down = index in (2, 7, 12)
        rows.append(
            {
                "trade_date": day,
                "code": "000001",
                "close": 9.5 if down else 10.0,
                "prev_close": 10.0,
                "amount": 2.0e8 if down else 1.0e8,
                "float_shares": 1.0e9,
                "listed_days": 500.0,
                "eligible": True,
                "is_suspended": False,
            }
        )
    for day in dates[-5:]:
        rows.append(
            {
                "trade_date": day,
                "code": "000002",
                "close": 10.0,
                "prev_close": 10.0,
                "amount": 1.0e8,
                "float_shares": 1.0e9,
                "listed_days": 500.0,
                "eligible": True,
                "is_suspended": False,
            }
        )
    return pd.DataFrame(rows)


def test_compute_daily_vol_surge_proxy_and_insufficient_history() -> None:
    panel = _proxy_panel()
    as_of = panel["trade_date"].max()
    values, meta = compute_daily_vol_surge_proxy(panel, as_of)

    assert values["000001"] == pytest.approx(-0.05)
    assert values["000002"] is None
    assert meta["basis"] == "daily_proxy_1330"
    assert meta["method"] == "top20_amount_days_mean_return_15d"
    assert meta["lookback_days"] == 15
    assert meta["min_days"] == 10
    assert meta["n_codes"] == 2
    assert meta["resolved"] == 1
    assert meta["coverage"] == pytest.approx(0.5)
    assert meta["value_date"] == as_of

    short_values, short_meta = compute_daily_vol_surge_proxy(panel.iloc[:5], as_of)
    assert short_values["000001"] is None
    assert short_meta["basis"] == "missing"
    assert short_meta["resolved"] == 0


def test_compute_daily_vol_surge_proxy_masks_zero_price_and_resume_gap() -> None:
    dates = [
        day.strftime("%Y-%m-%d") for day in pd.bdate_range("2026-12-01", periods=15)
    ]
    rows = []
    for index, day in enumerate(dates):
        if index < 13:
            row = {
                "trade_date": day,
                "code": "000003",
                "close_1330": 10.0,
                "prev_close": 10.0,
                "amount": 1.0e8,
            }
        elif index == 13:
            row = {
                "trade_date": day,
                "code": "000003",
                "close_1330": 0.0,
                "prev_close": 10.0,
                "amount": 1.0e9,
            }
        else:
            row = {
                "trade_date": day,
                "code": "000003",
                "close_1330": 11.0,
                "prev_close": float("nan"),
                "amount": 2.0e8,
            }
        rows.append(row)
    values, meta = compute_daily_vol_surge_proxy(pd.DataFrame(rows), dates[-1])
    assert values["000003"] == pytest.approx(0.0)
    assert meta["resolved"] == 1
    assert meta["basis"] == "daily_proxy_1330"


def test_compute_daily_vol_surge_proxy_fallback_close_pct_change() -> None:
    dates = [
        day.strftime("%Y-%m-%d")
        for day in pd.bdate_range(end="2026-12-09", periods=15)
    ]
    rows = []
    for index, day in enumerate(dates):
        rows.append(
            {
                "trade_date": day,
                "code": "000003",
                "close": 9.5 if index == len(dates) - 1 else 10.0,
                "amount": 2.0e8 if index == len(dates) - 1 else 1.0e8,
            }
        )
    values, meta = compute_daily_vol_surge_proxy(
        pd.DataFrame(rows), dates[-1]
    )
    # 14 valid pct_change rows; top 3 amount days = as_of -5% + 2 flat days.
    assert values["000003"] == pytest.approx(-0.05 / 3.0)
    assert meta["basis"] == "daily_proxy_1330"
    assert meta["resolved"] == 1


def test_stock_hygiene_fills_missing_vol_surge_from_proxy() -> None:
    panel = _proxy_panel()
    as_of = panel["trade_date"].max()
    hygiene = build_stock_hygiene(panel, as_of=as_of).set_index("code")
    assert hygiene.loc["000001", "neg_vol_surge_ret_15d"] == pytest.approx(0.05)
    assert pd.isna(hygiene.loc["000002", "neg_vol_surge_ret_15d"])

    provided = panel.copy()
    provided["vol_surge_ret_15d"] = float("nan")
    mask = provided["trade_date"] == as_of
    provided.loc[mask, "vol_surge_ret_15d"] = 0.03
    provided.loc[mask & (provided["code"] == "000002"), "vol_surge_ret_15d"] = 0.01
    hygiene_provided = build_stock_hygiene(provided, as_of=as_of).set_index("code")
    assert hygiene_provided.loc["000001", "neg_vol_surge_ret_15d"] == pytest.approx(-0.03)
    assert hygiene_provided.loc["000002", "neg_vol_surge_ret_15d"] == pytest.approx(-0.01)


def test_compute_board_position_ma60_orders_boards_and_ignores_future() -> None:
    rows: list[dict] = []
    for index, day in enumerate(DATES):
        for code, base, step in (
            ("000001", 10.0, 0.05),
            ("000002", 10.0, 0.05),
            ("000003", 13.0, -0.05),
            ("000004", 13.0, -0.05),
        ):
            rows.append({"trade_date": day, "code": code, "close": base + step * index})
    for day in DATES[:10]:
        rows.append({"trade_date": day, "code": "000005", "close": 10.0})
    panel = pd.DataFrame(rows)
    members = {
        "880101": {"name": "强板块", "codes": ["000001", "000002"]},
        "880102": {"name": "弱板块", "codes": ["000003", "000004"]},
        "880103": {"name": "短历史", "codes": ["000005"]},
    }

    result = compute_board_position_ma60(panel, members, as_of=AS_OF)
    assert set(result) == {"880101", "880102"}
    assert result["880101"]["ma60_bias"] > 0.0
    assert result["880102"]["ma60_bias"] < 0.0
    assert result["880101"]["ma60_bias_pct"] == pytest.approx(1.0)
    assert result["880102"]["ma60_bias_pct"] == pytest.approx(0.0)

    alt = compute_board_position_ma60(
        panel.rename(columns={"close": "close_1330"}), members, as_of=AS_OF
    )
    assert _max_abs_delta(alt, result) < 1e-12

    future = _future_panel(panel)
    assert (
        _max_abs_delta(
            compute_board_position_ma60(future, members, as_of=AS_OF), result
        )
        == 0.0
    )


def test_supply_meta_board_position_and_vol_surge_basis() -> None:
    built = build_supply_for_date(_make_panel(), BOARD_MEMBERS, AS_OF, history_days=60)
    assert built.meta["status"] == "ok"
    assert built.meta["board_position_source"] == "daily_ma60"
    assert built.meta["vol_surge_resolved"] == 6
    assert built.meta["vol_surge_basis"] == "daily_proxy_1330"
    assert "位置:MA60NA" not in built.sectors["880001"]["semantic_card"]

    with_meta = build_supply_for_date(
        _make_panel(),
        BOARD_MEMBERS,
        AS_OF,
        history_days=60,
        vol_surge_meta={
            "method": "top20_amount_days_mean_return_15d",
            "lookback_days": 15,
            "min_days": 10,
            "coverage": 0.5,
            "value_date": AS_OF,
        },
    )
    assert with_meta.meta["vol_surge_method"] == "top20_amount_days_mean_return_15d"
    assert with_meta.meta["vol_surge_lookback_days"] == 15
    assert with_meta.meta["vol_surge_min_days"] == 10
    assert with_meta.meta["vol_surge_coverage"] == 0.5

    explicit = build_supply_for_date(
        _make_panel(),
        BOARD_MEMBERS,
        AS_OF,
        history_days=60,
        board_position={"880001": {"ma60_bias_pct": 0.9}},
    )
    assert explicit.meta["board_position_source"] == "caller"
    assert "位置:MA60高位(P90)" in explicit.sectors["880001"]["semantic_card"]


def test_sector_rows_expose_structured_ma60_fields(supply) -> None:
    for code in ("880001", "880002", "880003"):
        row = supply.sectors[code]
        assert "ma60_position" in row
        assert "ma60_bias" in row
        assert "ma60_bias_pct" in row
    row = supply.sectors["880001"]
    assert isinstance(row["ma60_position"], str)
    assert row["ma60_position"] != "NA"
    assert 0.0 <= row["ma60_bias_pct"] <= 1.0
    assert math.isfinite(row["ma60_bias"])
    assert f"位置:MA60{row['ma60_position']}" in row["semantic_card"]
    assert supply.meta["ma60_position_resolved"] == 3
    assert supply.meta["ma60_position_coverage"] == pytest.approx(1.0)


def test_sector_rows_caller_position_mapping_scalar_and_missing() -> None:
    built = build_supply_for_date(
        _make_panel(),
        BOARD_MEMBERS,
        AS_OF,
        history_days=60,
        board_position={
            "880001": {"ma60_bias": 0.042, "ma60_bias_pct": 0.9},
            "乙板块": 0.52,
        },
    )
    first = built.sectors["880001"]
    assert first["ma60_position"] == "高位(P90)"
    assert first["ma60_bias"] == pytest.approx(0.042)
    assert first["ma60_bias_pct"] == pytest.approx(0.9)
    assert "位置:MA60高位(P90)" in first["semantic_card"]

    second = built.sectors["880002"]
    assert second["ma60_position"] == "中位(P52)"
    assert second["ma60_bias"] is None
    assert second["ma60_bias_pct"] == pytest.approx(0.52)
    assert "位置:MA60中位(P52)" in second["semantic_card"]

    third = built.sectors["880003"]
    assert third["ma60_position"] is None
    assert third["ma60_bias"] is None
    assert third["ma60_bias_pct"] is None
    assert "位置:MA60NA" in third["semantic_card"]

    assert built.meta["board_position_source"] == "caller"
    assert built.meta["ma60_position_resolved"] == 2
    assert built.meta["ma60_position_coverage"] == pytest.approx(2.0 / 3.0)

    empty = build_supply_for_date(_make_panel(), {}, AS_OF, history_days=60)
    assert empty.meta["ma60_position_resolved"] == 0
    assert empty.meta["ma60_position_coverage"] == 0.0


def test_sector_rows_position_variants_and_nonfinite_values() -> None:
    stocks = {
        code: {
            "amount": 100.0e6,
            "close": 10.0,
            "float_mv": 1.0e9,
            "is_healthy_tradeable": True,
            "pct_abn_turn": 0.5,
            "pct_neg_surge": 0.5,
        }
        for code in ("000001", "000002", "000003", "000004", "000005", "000006")
    }
    table = build_sector_supply_table(
        stocks,
        BOARD_MEMBERS,
        as_of=AS_OF,
        board_position={
            "880001": {
                "ma60_position": "高位",
                "ma60_bias": float("inf"),
                "ma60_bias_pct": float("nan"),
            },
            "880002": {"ma60_bias": -0.03},
            "880003": 52,
        },
    )
    first = table["880001"]
    assert first["ma60_position"] == "高位"
    assert first["ma60_bias"] is None
    assert first["ma60_bias_pct"] is None
    assert "位置:MA60高位" in first["semantic_card"]

    second = table["880002"]
    assert second["ma60_position"] == "-3.0%"
    assert second["ma60_bias"] == pytest.approx(-0.03)
    assert second["ma60_bias_pct"] is None
    assert "位置:MA60-3.0%" in second["semantic_card"]

    third = table["880003"]
    assert third["ma60_position"] == "中位(P52)"
    assert third["ma60_bias"] is None
    assert third["ma60_bias_pct"] == pytest.approx(0.52)
    assert "位置:MA60中位(P52)" in third["semantic_card"]

    nonfinite = build_sector_supply_table(
        stocks,
        {"880001": BOARD_MEMBERS["880001"]},
        as_of=AS_OF,
        board_position={"880001": float("nan")},
    )["880001"]
    assert nonfinite["ma60_position"] is None
    assert nonfinite["ma60_bias"] is None
    assert nonfinite["ma60_bias_pct"] is None
    assert "位置:MA60NA" in nonfinite["semantic_card"]


def test_detect_panel_trading_gaps_weekday_and_weekend_guard() -> None:
    panel = pd.DataFrame(
        {"trade_date": ["2026-08-24", "2026-08-25", "2026-08-27", "2026-08-28"]}
    )
    assert _detect_panel_trading_gaps(panel, is_trading_day=lambda day: True) == [
        "2026-08-26"
    ]
    # 周末（8/29 周六、8/30 周日）即使谓词返回 True 也绝不标记为缺失
    spanning = pd.DataFrame(
        {"trade_date": ["2026-08-24", "2026-08-27", "2026-08-31"]}
    )
    assert _detect_panel_trading_gaps(spanning, is_trading_day=lambda day: True) == [
        "2026-08-25",
        "2026-08-26",
        "2026-08-28",
    ]
    holiday = pd.Timestamp("2026-08-26").date()
    assert (
        _detect_panel_trading_gaps(panel, is_trading_day=lambda day: day != holiday)
        == []
    )


def test_detect_panel_trading_gaps_calendar_error_fail_open(monkeypatch) -> None:
    import src.core.trading_calendar as trading_calendar

    panel = pd.DataFrame(
        {"trade_date": ["2026-08-24", "2026-08-27", "2026-09-01"]}
    )

    def _raise(*_args, **_kwargs):
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr(trading_calendar, "is_market_open", _raise)
    assert _detect_panel_trading_gaps(panel) == [
        "2026-08-25",
        "2026-08-26",
        "2026-08-28",
        "2026-08-31",
    ]


def test_build_supply_meta_reports_panel_trading_gaps(caplog) -> None:
    panel = _make_panel()
    clean = build_supply_for_date(panel, BOARD_MEMBERS, AS_OF, history_days=60)
    assert clean.meta["panel_gap_detected"] is False
    assert clean.meta["panel_missing_trading_day_count"] == 0
    assert clean.meta["panel_missing_trading_days"] == []

    gap_date = "2026-08-26"  # 周三（非节假日），位于 DATES 区间内
    assert gap_date in DATES
    holed = panel.loc[panel["trade_date"] != gap_date].reset_index(drop=True)
    with caplog.at_level("WARNING", logger="src.got.node2.defensive_supply"):
        built = build_supply_for_date(holed, BOARD_MEMBERS, AS_OF, history_days=60)
    assert built.meta["panel_gap_detected"] is True
    assert built.meta["panel_missing_trading_day_count"] == 1
    assert built.meta["panel_missing_trading_days"] == [gap_date]
    assert any(gap_date in record.getMessage() for record in caplog.records)

def test_macro_same_time_history_uses_current_as_of_and_basis() -> None:
    panel = _make_panel()
    prior_dates = DATES[:-1]
    history = {
        day: (500.0e6 if index < 30 else 700.0e6)
        for index, day in enumerate(prior_dates)
    }
    # 面板当前值 620e6 应覆盖历史中同日值；未来日期必须被忽略。
    history[AS_OF] = 999.0e9
    history["2026-12-31"] = 1.0e18
    history[pd.Timestamp("2026-12-18")] = -1.0

    macro = build_macro_context_readonly(
        panel, as_of=AS_OF, amount_1330_history=history
    )
    assert macro["amount_pct60_basis"] == "intraday_1330_same_time"
    assert macro["amount_pct60_days"] == 60
    assert macro["amount_pct60_window_start"] == DATES[0]
    assert macro["amount_pct60_window_end"] == AS_OF
    assert macro["amount_pct60_includes_as_of"] is True
    assert macro["amount_pct60"] == pytest.approx(30.0 / 59.0, abs=1e-4)
    assert macro["above_ma20_ratio_basis"] == (
        "current_close_vs_rolling_ma20_available_panel_dates"
    )
    assert any("same_time" in note for note in macro["notes"])

    built = build_supply_for_date(
        panel,
        BOARD_MEMBERS,
        AS_OF,
        history_days=60,
        amount_1330_history=history,
    )
    assert built.macro["amount_pct60_basis"] == "intraday_1330_same_time"
    assert built.meta["amount_pct60_basis"] == "intraday_1330_same_time"
    assert built.meta["amount_pct60_days"] == 60
    assert built.meta["amount_pct60_window_start"] == DATES[0]
    assert built.meta["amount_pct60_window_end"] == AS_OF


def test_macro_same_time_history_falls_back_to_history_as_of_without_panel_rows() -> None:
    panel = _make_panel()
    without_as_of = panel.loc[panel["trade_date"] != AS_OF].reset_index(drop=True)
    history = {day: 500.0e6 for day in DATES[:-1]}
    history[AS_OF] = 620.0e6
    macro = build_macro_context_readonly(
        without_as_of, as_of=AS_OF, amount_1330_history=history
    )
    assert macro["amount_pct60_basis"] == "intraday_1330_same_time"
    assert macro["amount_pct60_window_end"] == AS_OF
    # 59 个 500e6 + 当前 620e6 => 当前最大，midrank=1.0
    assert macro["amount_pct60"] == pytest.approx(1.0, abs=1e-4)


def test_macro_lagged_fallback_labels_and_percentile() -> None:
    constant = _make_panel()
    constant["amount"] = 100.0
    macro = build_macro_context_readonly(constant, as_of=AS_OF)
    assert macro["amount_pct60_basis"] == "completed_days_lagged"
    assert macro["amount_pct60_includes_as_of"] is False
    assert macro["amount_pct60_days"] == 60
    assert macro["amount_pct60_window_start"] == DATES[0]
    assert macro["amount_pct60_window_end"] == AS_OF
    assert macro["amount_pct60"] == pytest.approx(0.5, abs=1e-4)
    assert "T-1 lagged baseline" in macro["amount_pct60_note"]
    assert "amount_pct60_includes_as_of=false" in macro["amount_pct60_note"]

    varied = build_macro_context_readonly(_make_panel(), as_of=AS_OF)
    assert varied["amount_pct60_basis"] == "completed_days_lagged"
    assert varied["amount_pct60"] == pytest.approx(0.0, abs=1e-4)
    assert varied["ice_point"] is True


def test_macro_insufficient_history_sets_missing_basis() -> None:
    panel = _make_panel(dates=[AS_OF])
    macro = build_macro_context_readonly(
        panel, as_of=AS_OF, amount_1330_history={AS_OF: 620.0e6}
    )
    assert macro["amount_pct60"] is None
    assert macro["amount_pct60_basis"] == "missing"
    assert macro["amount_pct60_days"] == 0
    assert macro["amount_pct60_window_start"] is None
    assert macro["amount_pct60_window_end"] is None
    assert macro["ice_point"] is False
    assert any("amount_pct60_basis=missing" in note for note in macro["notes"])


def test_macro_future_history_dates_do_not_change_result() -> None:
    panel = _make_panel()
    base_history = {
        day: (500.0e6 if index < 30 else 700.0e6)
        for index, day in enumerate(DATES[:-1])
    }
    with_future = dict(base_history)
    with_future["2026-12-18"] = 1.0e18
    with_future["2026-12-31"] = 1.0e18

    base = build_macro_context_readonly(
        panel, as_of=AS_OF, amount_1330_history=base_history
    )
    perturbed = build_macro_context_readonly(
        panel, as_of=AS_OF, amount_1330_history=with_future
    )
    assert perturbed["amount_pct60"] == base["amount_pct60"]
    assert perturbed["amount_pct60_days"] == base["amount_pct60_days"]
    assert perturbed["amount_pct60_window_end"] == AS_OF
    assert perturbed["amount_pct60_basis"] == "intraday_1330_same_time"
