# -*- coding: utf-8 -*-
"""``src.got.v6.nav`` 的离线单测。"""

from __future__ import annotations

import math

import pytest

from src.got.v6.nav import (
    DEFAULT_COST,
    calmar,
    daily_returns,
    deterministic_order,
    max_drawdown,
    net_return,
    sharpe,
    tranche_nav,
)


def test_net_return_formula():
    assert net_return(0.1, 0.0) == pytest.approx(0.1)
    assert net_return(0.1, 0.002) == pytest.approx(1.1 * 0.998 - 1.0)


def test_deterministic_order_pred_desc_code_asc():
    assert deterministic_order({"B": 0.5, "A": 0.5, "C": 0.9}) == ["C", "A", "B"]
    assert deterministic_order({"A": float("nan"), "B": 0.1}) == ["B", "A"]


def test_single_tranche_one_day():
    nav = tranche_nav([[0.1]], cost=0.0)
    assert nav == pytest.approx([1.0, 1.1])


def test_two_tranche_overlap_math():
    # H=2：t0 cohort [0.1,0.0]，t1 cohort [0.0,0.2]
    # day0: 0.5*0.1 = 0.05 -> 1.05
    # day1: cohort0 第 2 日 0.0 + cohort1 第 1 日 0.0 -> 1.05
    # day2: cohort1 第 2 日 0.2 -> 0.5*0.2 = 0.1 -> 1.155
    nav = tranche_nav([[0.1, 0.0], [0.0, 0.2]], cost=0.0)
    assert nav == pytest.approx([1.0, 1.05, 1.05, 1.155])


def test_cost_applied_only_on_cohort_entry_day():
    nav = tranche_nav([[0.1, 0.0], [0.0, 0.2]], cost=DEFAULT_COST)
    first = net_return(0.1, DEFAULT_COST)
    assert nav[1] == pytest.approx(1.0 + 0.5 * first)
    # 第二天：cohort1 首日毛收益 0.0 仍扣入场成本；cohort0 第二日不再扣
    second = 0.5 * 0.0 + 0.5 * net_return(0.0, DEFAULT_COST)
    assert nav[2] == pytest.approx(nav[1] * (1.0 + second))
    # 第三天：cohort1 第二日 0.2，不再扣成本；序列到最后一个 cohort 结束
    assert nav[3] == pytest.approx(nav[2] * (1.0 + 0.5 * 0.2))


def test_tranche_horizon_validation():
    with pytest.raises(ValueError):
        tranche_nav([])
    with pytest.raises(ValueError):
        tranche_nav([[0.1], [0.2, 0.3]])
    with pytest.raises(ValueError):
        tranche_nav([[0.1, 0.2], [0.1, 0.2], [0.1, 0.2]])


def test_daily_returns_and_metrics():
    nav = [1.0, 1.1, 1.21]
    assert daily_returns(nav) == pytest.approx([0.1, 0.1])
    assert len(daily_returns(nav)) == len(nav) - 1
    assert max_drawdown([1.0, 1.2, 0.9, 1.0]) == pytest.approx(0.25)
    assert max_drawdown([1.0, 1.1]) == 0.0
    assert sharpe(nav) is not None
    assert calmar(nav) is None  # 无回撤


def test_sharpe_none_on_flat_or_short():
    assert sharpe([1.0, 1.0, 1.0]) is None
    assert sharpe([1.0]) is None
    assert calmar([1.0, 1.1]) is None


def test_tranche_nav_daily_returns_roundtrip_has_no_leading_zero():
    nav = tranche_nav([[0.1, 0.0], [0.0, 0.2]], cost=0.0)
    returns = daily_returns(nav)
    assert len(returns) == len(nav) - 1
    assert returns[0] == pytest.approx(0.05)
    assert returns[0] != 0.0  # 起始 1.0 不再产生伪首日 0.0
