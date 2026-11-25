# -*- coding: utf-8 -*-
"""Node 6 融合标签：T+1 open -> T+h close、基准/秩、价格技术兜底。"""

from __future__ import annotations

from src.got.node6.fusion_labels import PriceBook, build_forward_labels

DATES = [f"2026-01-{index:02d}" for index in range(1, 12)]


def _payload():
    closes = {
        "A": [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
        "B": [20, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29],
        "C": [5, 5, 5, 6, 7, 8, 9, 10, 11, 12, 13],
    }
    return {
        code: {
            "name": code,
            "dates": DATES,
            "open": list(values),
            "close": list(values),
        }
        for code, values in closes.items()
    }


def test_forward_uses_t_plus_one_open_and_t_plus_h_close():
    book = PriceBook.from_payload(_payload())
    # A: open[t+1]=11, close[t+5]=15
    assert book.forward("A", DATES[0], 5) == 15 / 11 - 1
    # C: open[t+1]=5, close[t+5]=8
    assert book.forward("C", DATES[0], 5) == 8 / 5 - 1


def test_excess_and_rank():
    book = PriceBook.from_payload(_payload())
    labels = build_forward_labels(
        book,
        day=DATES[0],
        codes=["A", "B", "C"],
        benchmark_codes=["A", "B"],
        horizon=5,
        min_benchmark=2,
    )
    benchmark = ((15 / 11 - 1) + (24 / 20 - 1)) / 2
    assert labels["A"]["fwd_excess"] == (15 / 11 - 1) - benchmark
    assert labels["C"]["fwd_rank"] == 0.8333333333333334
    assert labels["A"]["fwd_rank"] == 0.5


def test_insufficient_benchmark_returns_none():
    book = PriceBook.from_payload(_payload())
    labels = build_forward_labels(
        book,
        day=DATES[0],
        codes=["A", "C"],
        benchmark_codes=["MISSING"],
        horizon=5,
        min_benchmark=2,
    )
    assert labels["A"]["fwd_return"] is None
    assert labels["A"]["fwd_excess"] is None


def test_momentum_and_drawdown():
    payload = {
        "A": {
            "name": "A",
            "dates": [f"2026-02-{index:02d}" for index in range(1, 22)],
            "open": list(range(10, 31)),
            "close": list(range(10, 31)),
        }
    }
    book = PriceBook.from_payload(payload)
    day = "2026-02-21"
    assert book.momentum("A", day, 5) == 30 / 25 - 1
    assert book.drawdown_20d("A", day) == 0.0
    assert book.drawdown_20d("A", "2026-02-06") is None
