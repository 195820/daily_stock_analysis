# -*- coding: utf-8 -*-
"""Node 7 主驱动板块归因（纯函数，无 IO）。

口径：
- 主板块以个股所属 TDX 板块在 20d / 60d 收益窗口上的分位排名等权合成；
- 20d 与 60d 各自在「该窗口有有限指标」的候选板块内计算 0~1 分位（高收益高分位）；
- 两窗口等权平均；并列时按 board_code 升序确定；
- 人工指定（manual_override）优先级最高，不覆盖、不触发漂移；
- 当前主板块与新主板块分位差 >= DRIFT_MARGIN 时标记漂移。

本模块只依赖标准库与 ``src.got.board_aliases``，import 时不读写文件、不联网。
"""
from __future__ import annotations

from datetime import date, datetime
import json
import math
from typing import Any, Iterable, Mapping, Optional, Sequence

from src.got.board_aliases import normalize_sector_name, sector_name_variants

DRIFT_MARGIN = 0.15
WINDOW_BASIS = "20d+60d"
_WINDOWS: tuple[int, int] = (20, 60)
# 板块指标缓存相对评估日允许的最大滞后天数（日历日）；超过则自动归因降级为 unknown。
MAX_METRICS_STALE_DAYS = 10


def _normalize_code(value: Any) -> Optional[str]:
    if value is None:
        return None
    code = str(value).strip()
    return code or None


def parse_secondary_driver_codes(raw: Any) -> tuple[str, ...]:
    """解析次级驱动板块代码：JSON 字符串 / list / tuple，strip 后保序去重。"""
    if raw is None:
        return ()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ()
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            if text.startswith("[") or text.startswith("{"):
                return ()
            parsed = [part for part in text.split(",")]
        if isinstance(parsed, (list, tuple, set)):
            items: Iterable[Any] = parsed
        elif isinstance(parsed, (str, int)):
            items = [parsed]
        else:
            items = ()
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return ()

    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item is None or isinstance(item, (dict, list, tuple, set)):
            continue
        code = str(item).strip()
        if not code or code in seen:
            continue
        seen.add(code)
        out.append(code)
    return tuple(out)


def _name_key(name: Any) -> str:
    """板块名归一化键：去首尾空白、压缩内部空白、大小写不敏感。"""
    return " ".join(str(name).strip().split()).casefold()


def resolve_board_code_by_name(
    sector_name: Optional[str],
    name_to_code: Optional[Mapping[str, str]],
) -> Optional[str]:
    """用别名表 + 规范化精确匹配板块名到 board_code；未命中返回 None（绝不猜测）。"""
    if not sector_name or not name_to_code:
        return None
    lookup: dict[str, str] = {}
    for raw_name in sorted(name_to_code, key=lambda x: str(x)):
        code = _normalize_code(name_to_code.get(raw_name))
        if code is None:
            continue
        key = _name_key(raw_name)
        if key and key not in lookup:
            lookup[key] = code
    if not lookup:
        return None

    raw = str(sector_name).strip()
    if not raw:
        return None
    canonical = normalize_sector_name(raw)
    candidates: list[str] = [raw, canonical]
    for base in (raw, canonical):
        candidates.extend(sector_name_variants(base))
    seen: set[str] = set()
    for candidate in candidates:
        key = _name_key(candidate)
        if not key or key in seen:
            continue
        seen.add(key)
        code = lookup.get(key)
        if code:
            return code
    return None


def _finite_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _metric_value(entry: Any, field: str) -> Optional[float]:
    if not isinstance(entry, Mapping):
        return None
    return _finite_float(entry.get(field))


def _window_percentiles(values: Mapping[str, float]) -> dict[str, float]:
    """对单窗口收益做升序排名分位（0~1），并列取平均名次。"""
    n = len(values)
    if n == 0:
        return {}
    ordered = sorted(values.items(), key=lambda item: (item[1], item[0]))
    out: dict[str, float] = {}
    idx = 0
    while idx < n:
        end = idx
        while end + 1 < n and ordered[end + 1][1] == ordered[idx][1]:
            end += 1
        start_rank = idx + 1
        end_rank = end + 1
        avg_rank = (start_rank + end_rank) / 2.0
        percentile = 1.0 if n == 1 else (avg_rank - 1.0) / (n - 1.0)
        for pos in range(idx, end + 1):
            out[ordered[pos][0]] = percentile
        idx = end + 1
    return out


def _normalize_board_list(stock_board_codes: Any) -> tuple[str, ...]:
    if not stock_board_codes:
        return ()
    if isinstance(stock_board_codes, str):
        raw_items: Iterable[Any] = [stock_board_codes]
    elif isinstance(stock_board_codes, Mapping):
        raw_items = stock_board_codes.keys()
    else:
        raw_items = stock_board_codes
    codes: set[str] = set()
    for item in raw_items:
        code = _normalize_code(item)
        if code:
            codes.add(code)
    return tuple(sorted(codes))


def _to_iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    elif " " in text and len(text) > 10:
        text = text.split(" ", 1)[0]
    return text


def _parse_iso_date(value: Any) -> Optional[date]:
    """把 ISO 日期（或 datetime）解析为 date；非 ISO 输入返回 None（不猜测）。"""
    text = _to_iso_date(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def dual_window_attribution(
    stock_board_codes: Iterable[str],
    board_metrics: Optional[Mapping[str, Mapping[str, Any]]],
    *,
    manual_override: Optional[str] = None,
    current_primary: Optional[str] = None,
    existing_sector_name: Optional[str] = None,
    name_to_code: Optional[Mapping[str, str]] = None,
    as_of: Any = None,
    metrics_as_of: Any = None,
    max_stale_days: int = MAX_METRICS_STALE_DAYS,
) -> dict[str, Any]:
    """双窗口（20d + 60d）分位排名归因，返回主/次板块与漂移判定。

    ``as_of`` 与 ``metrics_as_of`` 均可解析为 ISO 日期时，按日历日计算指标滞后
    天数；滞后超过 ``max_stale_days``（默认 ``MAX_METRICS_STALE_DAYS`` = 10 个
    日历日）则自动归因降级为 ``unknown_primary`` / ``method="stale_metrics"``，
    仅保留预览字段；有效的 ``manual_override`` 仍优先于陈旧判定。
    """
    board_codes = _normalize_board_list(stock_board_codes)
    metrics = board_metrics if isinstance(board_metrics, Mapping) else {}

    as_of_text = _to_iso_date(as_of)
    metrics_as_of_text = _to_iso_date(metrics_as_of)
    as_of_date = _parse_iso_date(as_of)
    metrics_date = _parse_iso_date(metrics_as_of)
    staleness_days: Optional[int] = None
    stale_metrics = False
    if as_of_date is not None and metrics_date is not None:
        delta = (as_of_date - metrics_date).days
        if delta < 0:
            delta = 0
        staleness_days = delta
        stale_metrics = delta > max_stale_days

    window_pcts: dict[str, dict[str, float]] = {}
    for window in _WINDOWS:
        field = f"return_{window}d"
        values: dict[str, float] = {}
        for code in board_codes:
            value = _metric_value(metrics.get(code), field)
            if value is not None:
                values[code] = value
        window_pcts[f"{window}d"] = _window_percentiles(values)

    combined: dict[str, float] = {}
    for code in board_codes:
        available = [
            window_pcts[key][code]
            for key in window_pcts
            if code in window_pcts[key]
        ]
        if available:
            combined[code] = sum(available) / len(available)

    ranked = sorted(combined, key=lambda code: (-combined[code], code))
    scores = {code: round(combined[code], 4) for code in sorted(combined)}

    override = _normalize_code(manual_override)
    if override is not None and override not in board_codes:
        # 人工覆写只能指向该个股 PIT 板块范围内的代码；越界按无效处理，
        # 回落到双窗口归因 / unknown_primary，禁止凭覆写注入个股未持有的板块。
        override = None
    current = _normalize_code(current_primary)
    legacy_board_code = resolve_board_code_by_name(existing_sector_name, name_to_code)

    drift_from: Optional[str] = None
    drift_to: Optional[str] = None
    drift_detected = False

    preview_primary_board_code: Optional[str] = None
    preview_secondary_driver_codes: tuple[str, ...] = ()
    if override is not None:
        primary: Optional[str] = override
        secondary = tuple(code for code in ranked if code != override)[:2]
        unknown_primary = False
        method = "manual_override"
        attribution_basis = "manual_override"
    elif stale_metrics:
        # 指标缓存陈旧时绝不自动赋予主板块；保留排名作为诊断预览。
        primary = None
        secondary = ()
        unknown_primary = True
        method = "stale_metrics"
        attribution_basis = "stale_cache"
        preview_primary_board_code = ranked[0] if ranked else None
        preview_secondary_driver_codes = tuple(ranked[1:3])
    elif ranked:
        primary = ranked[0]
        secondary = tuple(code for code in ranked[1:3])
        unknown_primary = False
        method = "dual_window"
        attribution_basis = "dual_window"
        if current and current != primary:
            current_score = combined.get(current)
            selected_score = combined.get(primary)
            if (
                current_score is not None
                and selected_score is not None
                and selected_score - current_score >= DRIFT_MARGIN - 1e-12
            ):
                drift_detected = True
                drift_from = current
                drift_to = primary
    else:
        primary = None
        secondary = ()
        unknown_primary = True
        method = "unknown_primary"
        attribution_basis = "unknown_primary"

    return {
        "primary_board_code": primary,
        "secondary_driver_codes": secondary,
        # 兼容简写键（消费端优先读 *_board_code / *_driver_codes）
        "primary": primary,
        "secondary": secondary,
        "unknown_primary": unknown_primary,
        "method": method,
        "drift_detected": drift_detected,
        "drift_from": drift_from,
        "drift_to": drift_to,
        "scores": scores,
        "window_basis": WINDOW_BASIS,
        "legacy_board_code": legacy_board_code,
        "attribution_basis": attribution_basis,
        "stale_metrics": stale_metrics,
        "staleness_days": staleness_days,
        "metrics_as_of": metrics_as_of_text,
        "as_of": as_of_text,
        "preview_primary_board_code": preview_primary_board_code,
        "preview_secondary_driver_codes": preview_secondary_driver_codes,
    }


def board_returns_from_ohlcv(
    board_history: Optional[Mapping[str, Mapping[str, Any]]],
    as_of: Any,
    windows: Sequence[int] = _WINDOWS,
) -> dict[str, dict[str, Optional[float]]]:
    """从板块 OHLCV 历史计算截至 ``as_of`` 的 N 日简单收益。

    - 只使用 date <= as_of 的交易日，绝不使用未来行；
    - 日期乱序时按日期排序，重复日期保留最后一条；
    - 数据不足或收盘价缺失/非有限/非正基准 → None。
    """
    if not isinstance(board_history, Mapping):
        return {}
    cutoff = _to_iso_date(as_of)
    window_list = [int(w) for w in windows if int(w) > 0]

    result: dict[str, dict[str, Optional[float]]] = {}
    for code, profile in board_history.items():
        code_key = str(code)
        values: dict[str, Optional[float]] = {f"return_{w}d": None for w in window_list}
        if not isinstance(profile, Mapping):
            result[code_key] = values
            continue
        dates = profile.get("dates")
        closes = profile.get("close")
        if not isinstance(dates, (list, tuple)) or not isinstance(closes, (list, tuple)):
            result[code_key] = values
            continue

        by_date: dict[str, float] = {}
        for raw_date, raw_close in zip(dates, closes):
            iso = _to_iso_date(raw_date)
            if not iso:
                continue
            if cutoff is not None and iso > cutoff:
                continue
            close = _finite_float(raw_close)
            if close is None:
                continue
            by_date[iso] = close
        if not by_date:
            result[code_key] = values
            continue
        ordered_closes = [by_date[key] for key in sorted(by_date)]
        latest = ordered_closes[-1]
        for window in window_list:
            field = f"return_{window}d"
            if len(ordered_closes) < window + 1:
                values[field] = None
                continue
            base = ordered_closes[-1 - window]
            if base <= 0:
                values[field] = None
                continue
            values[field] = latest / base - 1.0
        result[code_key] = values
    return result
