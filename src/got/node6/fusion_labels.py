# -*- coding: utf-8 -*-
"""Node 6 融合面板的远期标签（T+1 open → T+h close）。

与 `scripts/audit_node6_v3_design.PriceBook` 口径一致；独立成库以便单测，
避免脚本 import 副作用。只做价格数学，不读决策上下文。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

DEFAULT_MIN_BENCHMARK = 3


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


@dataclass(frozen=True)
class PriceBook:
    """板块 OHLCV 缓存读取器（dates/open/close 三个等长序列）。"""

    boards: dict[str, dict]
    index: dict[str, dict[str, int]]

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "PriceBook":
        boards = {str(code): dict(entry or {}) for code, entry in payload.items()}
        index = {
            code: {str(day): position for position, day in enumerate(entry.get("dates") or [])}
            for code, entry in boards.items()
        }
        return cls(boards=boards, index=index)

    @classmethod
    def load(cls, path: Any) -> "PriceBook":
        import json
        from pathlib import Path

        return cls.from_payload(json.loads(Path(path).read_text(encoding="utf-8")))

    def forward(self, code: str, day: str, horizon: int) -> Optional[float]:
        entry = self.boards.get(str(code)) or {}
        idx = (self.index.get(str(code)) or {}).get(str(day))
        if idx is None:
            return None
        opens = entry.get("open") or []
        closes = entry.get("close") or []
        if idx + 1 >= len(opens) or idx + horizon >= len(closes):
            return None
        entry_px = _as_float(opens[idx + 1])
        exit_px = _as_float(closes[idx + horizon])
        if entry_px is None or entry_px <= 0 or exit_px is None:
            return None
        return exit_px / entry_px - 1.0

    def ma60_bias(self, code: str, day: str) -> Optional[float]:
        entry = self.boards.get(str(code)) or {}
        idx = (self.index.get(str(code)) or {}).get(str(day))
        closes = entry.get("close") or []
        if idx is None or idx < 59 or idx >= len(closes):
            return None
        window = [_as_float(value) for value in closes[idx - 59: idx + 1]]
        if any(value is None for value in window):
            return None
        ma60 = sum(value for value in window if value is not None) / 60.0
        if ma60 <= 0:
            return None
        return float(closes[idx]) / ma60 - 1.0

    def momentum(self, code: str, day: str, lookback: int) -> Optional[float]:
        """close[t] / close[t-lookback] − 1；缺价格返回 None。"""
        entry = self.boards.get(str(code)) or {}
        idx = (self.index.get(str(code)) or {}).get(str(day))
        closes = entry.get("close") or []
        if idx is None or idx < lookback or idx >= len(closes):
            return None
        current = _as_float(closes[idx])
        previous = _as_float(closes[idx - lookback])
        if current is None or previous is None or previous <= 0:
            return None
        return current / previous - 1.0

    def drawdown_20d(self, code: str, day: str) -> Optional[float]:
        """close[t] / max(close[t-19:t+1]) − 1；负值，越接近 0 越接近高点。"""
        entry = self.boards.get(str(code)) or {}
        idx = (self.index.get(str(code)) or {}).get(str(day))
        closes = entry.get("close") or []
        if idx is None or idx < 19 or idx >= len(closes):
            return None
        window = [_as_float(value) for value in closes[idx - 19: idx + 1]]
        if any(value is None for value in window):
            return None
        high = max(value for value in window if value is not None)
        current = _as_float(closes[idx])
        if current is None or high <= 0:
            return None
        return current / high - 1.0


def build_forward_labels(
    price_book: PriceBook,
    *,
    day: str,
    codes: Iterable[str],
    benchmark_codes: Iterable[str],
    horizon: int,
    min_benchmark: int = DEFAULT_MIN_BENCHMARK,
) -> dict[str, dict[str, Optional[float]]]:
    """返回 `{code: {fwd_return, fwd_excess, fwd_rank}}`。

    - 超额 = 板块收益 − K30 等权收益（只统计有价格的 benchmark 板块）；
    - benchmark 有效样本 < `min_benchmark` 时全部标签为 None（不造基准）；
    - `fwd_rank` 为孔径内可计算收益的百分位（0~1，越大越好）。
    """
    benchmark_returns = [
        value
        for code in benchmark_codes
        if (value := price_book.forward(str(code), day, horizon)) is not None
    ]
    if len(benchmark_returns) < min_benchmark:
        return {
            str(code): {"fwd_return": None, "fwd_excess": None, "fwd_rank": None}
            for code in codes
        }
    benchmark = sum(benchmark_returns) / len(benchmark_returns)

    result: dict[str, dict[str, Optional[float]]] = {}
    raw_returns: dict[str, float] = {}
    for code in codes:
        code = str(code)
        value = price_book.forward(code, day, horizon)
        if value is None:
            result[code] = {"fwd_return": None, "fwd_excess": None, "fwd_rank": None}
            continue
        raw_returns[code] = value
        result[code] = {
            "fwd_return": value,
            "fwd_excess": value - benchmark,
            "fwd_rank": None,
        }

    ordered = sorted(raw_returns.items(), key=lambda kv: (kv[1], kv[0]))
    n = len(ordered)
    index = 0
    while index < n:
        end = index
        while end + 1 < n and ordered[end + 1][1] == ordered[index][1]:
            end += 1
        rank = ((index + end) / 2.0 + 0.5) / n
        for slot in range(index, end + 1):
            result[ordered[slot][0]]["fwd_rank"] = rank
        index = end + 1
    return result
