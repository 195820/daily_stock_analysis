#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GOT v7 Phase 2：2026 Locked OOS 三臂对照 + 独立排雷副线（离线，零 LLM，零生产写入）。

口径源：``local://v7_contract.md`` §7 与 ``docs/got/plans/GOT_V7_PREREGISTRATION.md`` §4.2/§4.3。

执行边界
--------
- 只读 ``--panel``（``scripts/build_v7_features.py`` 产物）与 ``--phase1`` JSON；
- 不重建面板、不重新打标签、不读取未来数据（扩张窗口只用 fold 起点前的历史训练）；
- 固定 ``HistGradientBoostingRegressor(max_depth=3, max_iter=200, learning_rate=0.05,
  l2_regularization=1.0, random_state=0)``，OOS 上不做任何调参；
- 输出写 ``data/_replay/**``（默认），不触碰生产表 / GOT 归档 / 通知链路。

三臂
----
- Arm1：12 维 ``V7_FEATURES`` 全包直通；
- Arm2：Phase 1 精简包（``selected_features``）；缺失或 <2 维时整臂跳过并记录原因；
- Arm3：无树规则合成（不训练任何模型）：每日截面 z-score 的 A/C 方向因子 + B 目标交互
  指示项，等权平均。

判读
----
- 4 个非重叠季度扩张 OOS 折，``embargo = H``；另报全周期 6 折（仅 v6 横向对齐，不参与门禁）；
- 主标签 ``L_zscore_excess``，次标签 ``L_rank``；
- H-Tranche Top30/50/100，成本 0.20% / 0.30%，基准 Pool EW 与 Style-Matched EW；
- Gate 2 三条硬条件逐 arm/horizon/label 程序化判定（``pass`` + ``reasons``）；
- Phase 3 独立尾部排雷：H=15，剔除综合风险最差 20%，成本 0.20%。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.got.v6 import features as V6F  # noqa: E402
from src.got.v6 import nav as nav_lib  # noqa: E402
from src.got.v7.features import (  # noqa: E402
    NEGATIVE_FEATURES,
    V7_A_FEATURES,
    V7_C_FEATURES,
    V7_FEATURES,
)

DEFAULT_PANEL = "data/_replay/v7_panel.parquet"
DEFAULT_PHASE1 = "data/_replay/v7_intraday_1330_phase1.json"
DEFAULT_OUT = "data/_replay/v7_intraday_1330_phase2.json"
DEFAULT_OOS_START = "2026-01-01"
DEFAULT_OOS_END = "2026-11-09"
DEFAULT_HORIZONS = "10,15"

TRADING_DAYS = 252.0
COSTS = (0.002, 0.003)
TOP_KS = (30, 50, 100)
GATE_TOP_KS = (50, 100)
PRIMARY_LABEL = "L_zscore_excess"
SECONDARY_LABEL = "L_rank"
LABELS = (PRIMARY_LABEL, SECONDARY_LABEL)

UNIVERSE_COLUMN = "tier_amt65"
MIN_TRAIN_ROWS = 200
MIN_DECILE_ROWS = 20
BOOTSTRAP_RESAMPLES = 1000
BOOTSTRAP_SEED = 0
GATE2_COST_MULTIPLE = 1.8
MIN_FOLD_WINS = 3
MDD_TOLERANCE = 0.015
PHASE3_HORIZON = 15
PHASE3_DROP_FRACTION = 0.20
PHASE3_MIN_ANNUAL_EXCESS = 0.015
STYLE_MIN_POOL = 30
STYLE_MIN_CELL = 5
FOLDS4 = 4
FOLDS6 = 6

MODEL_PARAMS: dict[str, Any] = {
    "max_depth": 3,
    "max_iter": 200,
    "learning_rate": 0.05,
    "l2_regularization": 1.0,
    "random_state": 0,
}

RISK_FEATURES = ("vol_20d", "max_ret_20d", "turn_surprise_1330", "vol_surge_ret_15d")

REQUIRED_COLUMNS = (
    "code",
    "trade_date",
    "industry",
    "eligible",
    UNIVERSE_COLUMN,
    "entry_adj",
    "ln_float_mv",
)


# ── 基础工具 ──────────────────────────────────────────────────────────


def _resolve(path_text: str) -> Path:
    path = Path(path_text)
    return path if path.is_absolute() else ROOT / path


def _clean(value: Any) -> Any:
    """把 numpy / pandas 标量递归转成 JSON 可序列化类型；非有限浮点 → None。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.generic):
        return _clean(value.item())
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(item) for item in value]
    if isinstance(value, pd.Series):
        return [_clean(item) for item in value.tolist()]
    if value is pd.NaT:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return number if math.isfinite(number) else None


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(_clean(payload), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _finite_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _is_positive(value: Any) -> bool:
    number = _finite_or_none(value)
    return number is not None and number > 0


def _diff(left: Any, right: Any) -> float | None:
    first = _finite_or_none(left)
    second = _finite_or_none(right)
    if first is None or second is None:
        return None
    return first - second


def _max_or_none(values: Sequence[Any]) -> float | None:
    cleaned = [_finite_or_none(value) for value in values]
    usable = [value for value in cleaned if value is not None]
    return max(usable) if usable else None


def _cost_key(cost: float) -> str:
    return f"{cost:.3f}"


def _zscore_series(values: Any) -> pd.Series:
    """截面 z-score（ddof=1）；零方差返回全 0.0；<2 个有效值返回 NaN。"""
    series = pd.to_numeric(pd.Series(values), errors="coerce").astype("float64")
    mask = series.notna()
    count = int(mask.sum())
    if count < 2:
        return pd.Series(np.nan, index=series.index, dtype="float64")
    mean = float(series[mask].mean())
    std = float(series[mask].std(ddof=1))
    if not math.isfinite(std) or std <= 0:
        out = pd.Series(np.nan, index=series.index, dtype="float64")
        out[mask] = 0.0
        return out
    return (series - mean) / std


def _percentile_series(values: Any) -> pd.Series:
    series = pd.to_numeric(pd.Series(values), errors="coerce").astype("float64")
    return series.rank(method="average", pct=True)


def _parse_horizons(text: str) -> list[int]:
    values: list[int] = []
    for item in str(text).replace(";", ",").split(","):
        item = item.strip()
        if not item:
            continue
        number = int(item)
        if number <= 0:
            raise argparse.ArgumentTypeError("horizons 必须为正整数")
        values.append(number)
    if not values:
        raise argparse.ArgumentTypeError("至少需要一个 horizon")
    return sorted(set(values))


# ── 面板载入 ──────────────────────────────────────────────────────────


def _load_panel(path: Path, horizons: Sequence[int]) -> pd.DataFrame:
    frame = pd.read_parquet(path)
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    missing += [feature for feature in V7_FEATURES if feature not in frame.columns]
    for horizon in horizons:
        for column in (
            f"r_ex_{horizon}",
            f"L_zscore_excess_{horizon}",
            f"L_rank_{horizon}",
        ):
            if column not in frame.columns:
                missing.append(column)
    if missing:
        raise ValueError(f"面板缺少列: {sorted(set(missing))}")

    parsed = pd.to_datetime(frame["trade_date"], errors="coerce")
    keep = parsed.notna()
    if not bool(keep.any()):
        raise ValueError("面板 trade_date 无法解析")
    frame = frame.loc[keep].copy()
    frame["trade_date"] = parsed.loc[keep].dt.strftime("%Y-%m-%d")
    frame = frame[frame["code"].notna()].copy()
    frame["code"] = frame["code"].astype(str)
    frame["industry"] = frame["industry"].astype(object).fillna("其他").astype(str)
    for flag in ("eligible", UNIVERSE_COLUMN):
        frame[flag] = frame[flag].fillna(False).astype(bool)
    frame["entry_adj"] = pd.to_numeric(frame["entry_adj"], errors="coerce")
    frame["ln_float_mv"] = pd.to_numeric(frame["ln_float_mv"], errors="coerce")
    if frame.empty:
        raise ValueError("面板为空")
    return frame


def _load_phase1_selection(path: Path) -> tuple[list[str], dict[str, Any]]:
    if not path.exists():
        return [], {"status": "skipped", "reason": "phase1_json_missing", "path": str(path)}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], {"status": "skipped", "reason": f"phase1_json_unreadable: {exc}", "path": str(path)}

    raw = payload.get("selected_features") or []
    names: list[str] = []
    for item in raw:
        if isinstance(item, Mapping):
            item = item.get("feature") or item.get("name")
        if isinstance(item, str):
            base = item[: -len("_orth")] if item.endswith("_orth") else item
            if base in V7_FEATURES and base not in names:
                names.append(base)
    status: dict[str, Any] = {
        "status": "active" if len(names) >= 2 else "skipped",
        "path": str(path),
        "selected": names,
        "raw_count": len(raw),
    }
    if len(names) < 2:
        status["reason"] = "selected_features_lt_2"
    gate = payload.get("gate1")
    if isinstance(gate, Mapping):
        status["gate1_pass"] = gate.get("pass")
    return names, status


# ── 交易日网格 / 折叠 ────────────────────────────────────────────────


@dataclass(frozen=True)
class Grid:
    calendar: list[str]
    position: dict[str, int]
    values: np.ndarray
    column_of: dict[str, int]


def _build_grid(panel: pd.DataFrame) -> Grid:
    calendar = sorted(panel["trade_date"].unique().tolist())
    base = panel[["trade_date", "code", "entry_adj"]].drop_duplicates(
        subset=["trade_date", "code"], keep="first"
    )
    pivot = base.pivot(index="trade_date", columns="code", values="entry_adj")
    pivot = pivot.reindex(calendar)
    pivot = pivot.ffill()
    values = pivot.to_numpy(dtype="float64")
    column_of = {str(code): idx for idx, code in enumerate(pivot.columns)}
    position = {day: idx for idx, day in enumerate(calendar)}
    return Grid(calendar=calendar, position=position, values=values, column_of=column_of)


def _equal_folds(dates: Sequence[str], n_folds: int) -> list[dict[str, Any]]:
    ordered = list(dates)
    if not ordered or n_folds <= 0:
        return []
    count = min(n_folds, len(ordered))
    size = max(1, len(ordered) // count)
    folds: list[dict[str, Any]] = []
    for idx in range(count):
        start = idx * size
        end = len(ordered) if idx == count - 1 else (idx + 1) * size
        block = ordered[start:end]
        if block:
            folds.append({"name": f"fold{idx + 1}", "dates": list(block)})
    return folds


def _quarterly_folds(dates: Sequence[str]) -> tuple[list[dict[str, Any]], str]:
    grouped: dict[tuple[str, int], list[str]] = {}
    for day in dates:
        try:
            year = day[:4]
            month = int(day[5:7])
        except (ValueError, IndexError):
            continue
        grouped.setdefault((year, (month - 1) // 3 + 1), []).append(day)
    folds = [
        {"name": f"{year}Q{quarter}", "dates": block}
        for (year, quarter), block in sorted(grouped.items())
        if block
    ]
    if len(folds) == FOLDS4:
        return folds, "calendar_quarter"
    return _equal_folds(dates, FOLDS4), "equal_contiguous"


def _fold_definitions(folds: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for fold in folds:
        dates = list(fold["dates"])
        out.append(
            {
                "fold": fold["name"],
                "start": dates[0],
                "end": dates[-1],
                "n_dates": len(dates),
            }
        )
    return out


# ── 收益序列 / 净值 ──────────────────────────────────────────────────


def _cohort_series(
    codes: Sequence[str], pos: int, horizon: int, grid: Grid
) -> list[float] | None:
    if pos + horizon >= len(grid.calendar):
        return None
    columns = np.array(
        [grid.column_of[str(code)] for code in codes if str(code) in grid.column_of],
        dtype=int,
    )
    if len(columns) == 0:
        return None
    returns: list[float] = []
    for step in range(1, horizon + 1):
        previous = grid.values[pos + step - 1, columns]
        current = grid.values[pos + step, columns]
        valid = np.isfinite(previous) & np.isfinite(current) & (previous > 0)
        if not valid.any():
            return None
        returns.append(float(np.mean(current[valid] / previous[valid] - 1.0)))
    return returns


def _cohorts(
    selection: Mapping[str, Sequence[str]], grid: Grid, horizon: int
) -> dict[int, list[float]]:
    out: dict[int, list[float]] = {}
    for day, codes in selection.items():
        pos = grid.position.get(str(day))
        if pos is None:
            continue
        series = _cohort_series(codes, pos, horizon, grid)
        if series is not None:
            out[pos] = series
    return out


def _style_cohorts(
    universe_rows: pd.DataFrame, grid: Grid, horizon: int
) -> dict[int, list[float]]:
    """行业 × 市值三档等权；单元格 <5 只跳过；单元格收益再等权平均。"""
    out: dict[int, list[float]] = {}
    if universe_rows.empty:
        return out
    frame = universe_rows[["trade_date", "code", "industry", "ln_float_mv"]].copy()
    frame["ln_float_mv"] = pd.to_numeric(frame["ln_float_mv"], errors="coerce")
    frame = frame[np.isfinite(frame["ln_float_mv"].to_numpy(dtype="float64"))]
    if frame.empty:
        return out
    for day, block in frame.groupby("trade_date", sort=True):
        pos = grid.position.get(str(day))
        if pos is None or pos + horizon >= len(grid.calendar):
            continue
        if len(block) < STYLE_MIN_POOL:
            continue
        try:
            block = block.assign(
                _size=pd.qcut(block["ln_float_mv"], 3, labels=False, duplicates="drop")
            )
        except ValueError:
            continue
        block = block[block["_size"].notna()]
        cell_series: list[list[float]] = []
        for (_, _), cell in block.groupby(["industry", "_size"], sort=False):
            if len(cell) < STYLE_MIN_CELL:
                continue
            series = _cohort_series(cell["code"].astype(str).tolist(), pos, horizon, grid)
            if series is not None:
                cell_series.append(series)
        if not cell_series:
            continue
        stacked = np.asarray(cell_series, dtype="float64")
        out[pos] = [float(value) for value in stacked.mean(axis=0)]
    return out


def _nav_from_cohorts(
    cohorts: Mapping[int, Sequence[float]], horizon: int, cost: float
) -> list[float]:
    """连续 H-Tranche 净值：每日部署 1/H 资金，持有 H 个交易日。

    ``nav.tranche_nav`` 只接受恰好 H 个连续 cohort，因此仅在该情形直接调用；
    更长窗口按同一递推延展：``day = position + k``（k=0 为入场日，成本在 k=0
    扣除），当日组合收益 = 活跃 cohort 收益之和 / H，未部署资金收益为 0。
    """
    positions = sorted(cohorts)
    if not positions:
        return [1.0]
    if len(positions) == horizon and positions == list(
        range(positions[0], positions[0] + horizon)
    ):
        return nav_lib.tranche_nav(
            [list(cohorts[position]) for position in positions], cost=cost
        )

    daily: dict[int, float] = {}
    for position in positions:
        series = cohorts[position]
        for step in range(min(horizon, len(series))):
            gross = float(series[step])
            contribution = nav_lib.net_return(gross, cost) if step == 0 else gross
            key = position + step
            daily[key] = daily.get(key, 0.0) + contribution

    start = positions[0]
    last_exit = positions[-1] + horizon - 1
    series_out = [1.0]
    value = 1.0
    for day in range(start, last_exit + 1):
        value *= 1.0 + daily.get(day, 0.0) / horizon
        series_out.append(value)
    return series_out


def _nav_metrics(series: Sequence[float]) -> dict[str, Any]:
    if len(series) < 3:
        return {
            "sharpe": None,
            "calmar": None,
            "max_drawdown": None,
            "annualized_return": None,
        }
    annual: float | None = None
    if series[0] > 0 and series[-1] > 0:
        years = (len(series) - 1) / TRADING_DAYS
        if years > 0:
            annual = series[-1] ** (1.0 / years) - 1.0
    return {
        "sharpe": nav_lib.sharpe(series),
        "calmar": nav_lib.calmar(series),
        "max_drawdown": nav_lib.max_drawdown(series),
        "annualized_return": annual,
    }


def _beats(strategy: Mapping[str, Any], benchmark: Mapping[str, Any]) -> bool:
    """Sharpe 与 Calmar 同时严格占优（缺失视为不占优）。"""
    for metric in ("sharpe", "calmar"):
        left = _finite_or_none(strategy.get(metric))
        right = _finite_or_none(benchmark.get(metric))
        if left is None or right is None or not left > right:
            return False
    return True


def _bootstrap_ci(values: Sequence[Any]) -> dict[str, Any] | None:
    usable = np.asarray(
        [value for value in (_finite_or_none(item) for item in values) if value is not None],
        dtype="float64",
    )
    if len(usable) < MIN_DECILE_ROWS:
        return None
    rng = np.random.RandomState(BOOTSTRAP_SEED)
    indices = rng.randint(0, len(usable), size=(BOOTSTRAP_RESAMPLES, len(usable)))
    means = usable[indices].mean(axis=1)
    return {
        "resamples": BOOTSTRAP_RESAMPLES,
        "seed": BOOTSTRAP_SEED,
        "mean": float(means.mean()),
        "lower": float(np.percentile(means, 2.5)),
        "upper": float(np.percentile(means, 97.5)),
    }


# ── 臂预测 ────────────────────────────────────────────────────────────


def _new_model() -> Any:
    from sklearn.ensemble import HistGradientBoostingRegressor

    return HistGradientBoostingRegressor(**MODEL_PARAMS)


def _fit_predict(
    panel: pd.DataFrame,
    grid: Grid,
    features: Sequence[str],
    label_column: str,
    horizon: int,
    folds: Sequence[Mapping[str, Any]],
    eligible: pd.Series,
) -> tuple[pd.Series, list[dict[str, Any]]]:
    """扩张窗口训练：每个 fold 只用 fold 起点前 ``H + 1`` 个交易日之外的历史。"""
    feature_list = list(features)
    target = pd.to_numeric(panel[label_column], errors="coerce")
    train_mask = eligible & target.notna()
    train_frame = panel.loc[train_mask, ["trade_date", *feature_list]]
    train_dates = train_frame["trade_date"].to_numpy()
    train_x = train_frame[feature_list].to_numpy(dtype="float64")
    train_y = target[train_mask].to_numpy(dtype="float64")

    predictions = pd.Series(np.nan, index=panel.index, dtype="float64")
    diagnostics: list[dict[str, Any]] = []
    for fold in folds:
        dates = list(fold["dates"])
        entry: dict[str, Any] = {
            "fold": fold["name"],
            "train_rows": 0,
            "test_rows": 0,
            "cutoff": None,
            "used": False,
        }
        if not dates:
            entry["reason"] = "empty_fold"
            diagnostics.append(entry)
            continue
        start_pos = grid.position.get(dates[0])
        if start_pos is None:
            entry["reason"] = "fold_start_off_calendar"
            diagnostics.append(entry)
            continue
        cutoff_pos = start_pos - horizon - 1
        if cutoff_pos < 0:
            entry["reason"] = "insufficient_history"
            diagnostics.append(entry)
            continue
        cutoff = grid.calendar[cutoff_pos]
        entry["cutoff"] = cutoff
        row_mask = train_dates <= cutoff
        count = int(row_mask.sum())
        entry["train_rows"] = count
        if count < MIN_TRAIN_ROWS:
            entry["reason"] = "train_rows_lt_min"
            diagnostics.append(entry)
            continue
        model = _new_model()
        model.fit(train_x[row_mask], train_y[row_mask])
        test_mask = panel["trade_date"].isin(set(dates)) & eligible
        entry["test_rows"] = int(test_mask.sum())
        if entry["test_rows"]:
            test_x = panel.loc[test_mask, feature_list].to_numpy(dtype="float64")
            predictions.loc[test_mask] = model.predict(test_x)
            entry["used"] = True
        diagnostics.append(entry)
    return predictions, diagnostics


def _oriented_features() -> tuple[str, ...]:
    return tuple(V7_A_FEATURES) + tuple(V7_C_FEATURES)


def _orientation(feature: str) -> float:
    return -1.0 if feature in NEGATIVE_FEATURES else 1.0


def _target_indicator(block: pd.DataFrame) -> pd.Series:
    """B 族目标交互指示项：高压缩 × 温和正向冲击（P50–P85）。"""
    compression = pd.concat(
        [
            _percentile_series(block["squeeze_amp_5_20"]),
            _percentile_series(block["squeeze_turn_5_60"]),
        ],
        axis=1,
    ).mean(axis=1, skipna=True)
    shock = pd.concat(
        [
            _percentile_series(block["ret_surprise_1330"]),
            _percentile_series(block["turn_surprise_1330"]),
            _percentile_series(block["cost_anchor_cross_60d"]),
        ],
        axis=1,
    ).mean(axis=1, skipna=True)

    high_cut = compression.quantile(2.0 / 3.0)
    moderate_low = shock.quantile(0.5)
    moderate_high = shock.quantile(0.85)
    indicator = (
        (compression >= high_cut) & (shock >= moderate_low) & (shock <= moderate_high)
    ).astype("float64")
    indicator[compression.isna() | shock.isna()] = np.nan
    return indicator


def _arm3_scores(panel: pd.DataFrame, eligible: pd.Series) -> pd.Series:
    """Arm3 无树规则合成：每日截面 z-score 的 A/C 方向因子 + B 指示项，等权平均。"""
    columns = [
        "trade_date",
        *_oriented_features(),
        "squeeze_amp_5_20",
        "squeeze_turn_5_60",
        "ret_surprise_1330",
        "turn_surprise_1330",
        "cost_anchor_cross_60d",
    ]
    rows = panel.loc[eligible, list(dict.fromkeys(columns))]
    scores = pd.Series(np.nan, index=panel.index, dtype="float64")
    features = _oriented_features()
    for _, block in rows.groupby("trade_date", sort=True):
        if len(block) < 5:
            continue
        parts: list[pd.Series] = [
            _zscore_series(block[feature]) * _orientation(feature) for feature in features
        ]
        parts.append(_zscore_series(_target_indicator(block)))
        matrix = pd.concat(parts, axis=1)
        available = matrix.notna().sum(axis=1)
        score = matrix.fillna(0.0).mean(axis=1)
        score = score.where(available >= 3)
        scores.loc[block.index] = score
    return scores


# ── 评估 ──────────────────────────────────────────────────────────────


def _decile_stats(
    scoped: pd.DataFrame, excess_column: str, horizon: int
) -> dict[str, Any]:
    per_day: list[tuple[str, list[float]]] = []
    for _, block in scoped.groupby("trade_date", sort=True):
        usable = block[["_prediction", excess_column]].dropna()
        if len(usable) < MIN_DECILE_ROWS:
            continue
        means = V6F.decile_means(usable["_prediction"], usable[excess_column], 10)
        if any(value is None for value in means):
            continue
        per_day.append((str(block["trade_date"].iloc[0]), [float(v) for v in means]))

    required = GATE2_COST_MULTIPLE * 0.002 * TRADING_DAYS / float(horizon)
    if not per_day:
        return {
            "n_days": 0,
            "decile_mean_excess": [None] * 10,
            "d10_horizon_mean_excess": None,
            "d10_annualized_gross_excess": None,
            "d10_rank": None,
            "d2_gt_d10": None,
            "bootstrap": None,
            "required_annual_excess": required,
        }

    aggregated = [float(np.mean([row[1][idx] for row in per_day])) for idx in range(10)]
    d10_series = [row[1][9] for row in per_day]
    rank_series = pd.Series(aggregated, dtype="float64").rank(
        ascending=False, method="min"
    )
    d10_rank = _finite_or_none(rank_series.iloc[9])
    mean_d10 = float(np.mean(d10_series))
    return {
        "n_days": len(per_day),
        "decile_mean_excess": aggregated,
        "d10_horizon_mean_excess": mean_d10,
        "d10_annualized_gross_excess": mean_d10 * TRADING_DAYS / float(horizon),
        "d10_rank": int(d10_rank) if d10_rank is not None else None,
        "d2_gt_d10": bool(aggregated[1] > aggregated[9]),
        "bootstrap": _bootstrap_ci(d10_series),
        "required_annual_excess": required,
        "d10_days": len(d10_series),
    }


def _bench_block(
    bench_cohorts: Mapping[str, Mapping[int, Sequence[float]]],
    folds: Sequence[Mapping[str, Any]],
    grid: Grid,
    horizon: int,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    fold_positions = {
        fold["name"]: {
            grid.position[day] for day in fold["dates"] if day in grid.position
        }
        for fold in folds
    }
    for cost in COSTS:
        key = _cost_key(cost)
        aggregate = {
            "pool_ew": _nav_metrics(
                _nav_from_cohorts(bench_cohorts["pool"], horizon, cost)
            ),
            "style_matched_ew": _nav_metrics(
                _nav_from_cohorts(bench_cohorts["style"], horizon, cost)
            ),
        }
        fold_metrics: dict[str, Any] = {}
        for fold_name, positions in fold_positions.items():
            fold_metrics[fold_name] = {
                "pool_ew": _nav_metrics(
                    _nav_from_cohorts(
                        {
                            pos: series
                            for pos, series in bench_cohorts["pool"].items()
                            if pos in positions
                        },
                        horizon,
                        cost,
                    )
                ),
                "style_matched_ew": _nav_metrics(
                    _nav_from_cohorts(
                        {
                            pos: series
                            for pos, series in bench_cohorts["style"].items()
                            if pos in positions
                        },
                        horizon,
                        cost,
                    )
                ),
            }
        out[key] = {"aggregate": aggregate, "folds": fold_metrics}
    return out


def _evaluate_arm(
    rows: pd.DataFrame,
    prediction: pd.Series,
    horizon: int,
    grid: Grid,
    folds: Sequence[Mapping[str, Any]],
    bench: Mapping[str, Any],
) -> dict[str, Any]:
    scoped = rows.copy()
    scoped["_prediction"] = prediction.reindex(scoped.index).astype("float64")
    coverage = (
        float(scoped["_prediction"].notna().mean()) if len(scoped) else 0.0
    )
    scoped = scoped[scoped["_prediction"].notna()]

    strategy_cohorts: dict[int, dict[int, list[float]]] = {}
    for top_k in TOP_KS:
        per_day: dict[str, list[str]] = {}
        for day, block in scoped.groupby("trade_date", sort=True):
            predictions = {
                str(code): float(value)
                for code, value in zip(block["code"], block["_prediction"])
            }
            ordered = nav_lib.deterministic_order(predictions)
            if ordered:
                per_day[str(day)] = ordered[:top_k]
        strategy_cohorts[top_k] = _cohorts(per_day, grid, horizon)

    portfolio: dict[str, Any] = {}
    for cost in COSTS:
        key = _cost_key(cost)
        bench_aggregate = bench[key]["aggregate"]
        cost_block: dict[str, Any] = {}
        for top_k in TOP_KS:
            metrics = _nav_metrics(
                _nav_from_cohorts(strategy_cohorts[top_k], horizon, cost)
            )
            cost_block[str(top_k)] = {
                "strategy": metrics,
                "pool_ew": bench_aggregate["pool_ew"],
                "style_matched_ew": bench_aggregate["style_matched_ew"],
                "excess_vs_pool": _diff(
                    metrics["annualized_return"],
                    bench_aggregate["pool_ew"]["annualized_return"],
                ),
                "excess_vs_style": _diff(
                    metrics["annualized_return"],
                    bench_aggregate["style_matched_ew"]["annualized_return"],
                ),
            }
        portfolio[key] = cost_block

    fold_rows: list[dict[str, Any]] = []
    fold_positions = {
        fold["name"]: {
            grid.position[day] for day in fold["dates"] if day in grid.position
        }
        for fold in folds
    }
    for fold in folds:
        fold_name = fold["name"]
        positions = fold_positions[fold_name]
        bench_fold = bench["0.002"]["folds"][fold_name]
        detail: dict[str, Any] = {
            "fold": fold_name,
            "n_dates": len(fold["dates"]),
            "top_k": {},
        }
        for top_k in GATE_TOP_KS:
            metrics = _nav_metrics(
                _nav_from_cohorts(
                    {
                        pos: series
                        for pos, series in strategy_cohorts[top_k].items()
                        if pos in positions
                    },
                    horizon,
                    0.002,
                )
            )
            detail["top_k"][str(top_k)] = {
                "strategy": metrics,
                "pool_ew": bench_fold["pool_ew"],
                "style_matched_ew": bench_fold["style_matched_ew"],
                "beats": {
                    "pool_ew": _beats(metrics, bench_fold["pool_ew"]),
                    "style_matched_ew": _beats(metrics, bench_fold["style_matched_ew"]),
                },
            }
        fold_rows.append(detail)

    return {
        "coverage": coverage,
        "portfolio": portfolio,
        "d10": _decile_stats(scoped, f"r_ex_{horizon}", horizon),
        "folds": fold_rows,
    }


def _gate2_conditions(result: Mapping[str, Any], horizon: int) -> list[dict[str, Any]]:
    portfolio = result["portfolio"]
    conditions: list[dict[str, Any]] = []

    # ① 绝对正效用红线：Top50 或 Top100 扣 0.20% 后 Sharpe>0 且 Calmar>0。
    top_block = {
        str(key): portfolio["0.002"][str(key)]["strategy"] for key in GATE_TOP_KS
    }
    passed_one = any(
        _is_positive(metrics.get("sharpe")) and _is_positive(metrics.get("calmar"))
        for metrics in top_block.values()
    )
    conditions.append(
        {
            "condition": "c1_absolute_positive_utility",
            "passed": bool(passed_one),
            "detail": {
                "cost": 0.002,
                "top50": top_block["50"],
                "top100": top_block["100"],
                "rule": "Top50 或 Top100 的 Sharpe>0 且 Calmar>0",
            },
        }
    )

    # ② 头部单调与成本厚度。
    deciles = result["d10"]
    bootstrap = deciles.get("bootstrap") or {}
    ci_lower = _finite_or_none(bootstrap.get("lower"))
    annualized = _finite_or_none(deciles.get("d10_annualized_gross_excess"))
    required = float(deciles.get("required_annual_excess") or 0.0)
    d10_rank = deciles.get("d10_rank")
    passed_two = bool(
        d10_rank is not None
        and d10_rank <= 2
        and not bool(deciles.get("d2_gt_d10"))
        and ci_lower is not None
        and ci_lower > 0
        and annualized is not None
        and annualized >= required
    )
    conditions.append(
        {
            "condition": "c2_head_monotonic_cost_thickness",
            "passed": passed_two,
            "detail": {
                "d10_rank": d10_rank,
                "d2_gt_d10": deciles.get("d2_gt_d10"),
                "bootstrap_lower": ci_lower,
                "d10_annualized_gross_excess": annualized,
                "required_annual_excess": required,
                "rule": "D10 前2桶、无 D2>D10、Bootstrap 下界>0、D10 年化毛超额 >= 1.8×换手成本",
            },
        }
    )

    # ③ 跨折稳健 + MDD 约束 + 0.30% 成本压测。
    folds = result.get("folds") or []
    detail_three: dict[str, Any] = {}
    passed_three = False
    for top_k in GATE_TOP_KS:
        key = str(top_k)
        wins = 0
        mdd_ok = True
        degradations: list[float | None] = []
        for fold in folds:
            entry = fold["top_k"][key]
            if entry["beats"]["pool_ew"] or entry["beats"]["style_matched_ew"]:
                wins += 1
            strategy_mdd = _finite_or_none(entry["strategy"].get("max_drawdown"))
            bench_mdds = [
                value
                for value in (
                    _finite_or_none(entry["pool_ew"].get("max_drawdown")),
                    _finite_or_none(entry["style_matched_ew"].get("max_drawdown")),
                )
                if value is not None
            ]
            if strategy_mdd is None or not bench_mdds:
                mdd_ok = False
                degradations.append(None)
                continue
            degradation = strategy_mdd - min(bench_mdds)
            degradations.append(degradation)
            if degradation > MDD_TOLERANCE:
                mdd_ok = False
        stress_excess = _max_or_none(
            [
                portfolio["0.003"][key].get("excess_vs_pool"),
                portfolio["0.003"][key].get("excess_vs_style"),
            ]
        )
        stress_ok = stress_excess is not None and stress_excess > 0
        detail_three[key] = {
            "fold_wins": wins,
            "n_folds": len(folds),
            "required_fold_wins": MIN_FOLD_WINS,
            "mdd_degradation": degradations,
            "mdd_tolerance": MDD_TOLERANCE,
            "mdd_ok": mdd_ok,
            "cost_030_excess": stress_excess,
            "cost_030_ok": stress_ok,
        }
        if wins >= MIN_FOLD_WINS and mdd_ok and stress_ok:
            passed_three = True
    conditions.append(
        {
            "condition": "c3_fold_robustness_mdd_cost_stress",
            "passed": bool(passed_three),
            "detail": {
                "top_k": detail_three,
                "rule": "Top50 或 Top100 在 >=3/4 折 Sharpe+Calmar 同时跑赢至少一套基准、MDD 劣化<=1.5pp、0.30% 成本下仍正超额",
            },
        }
    )
    return conditions


def _leaf_payload(
    result: Mapping[str, Any],
    horizon: int,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    conditions = _gate2_conditions(result, horizon)
    payload = {
        "coverage": result["coverage"],
        "portfolio": result["portfolio"],
        "d10": result["d10"],
        "folds": result["folds"],
        "pass": bool(all(item["passed"] for item in conditions)),
        "reasons": conditions,
    }
    if extra:
        payload.update(dict(extra))
    return payload


# ── Phase 3：独立尾部排雷 ────────────────────────────────────────────


def _risk_composite(block: pd.DataFrame) -> pd.Series:
    parts = [_zscore_series(block[feature]) for feature in RISK_FEATURES[:3]]
    parts.append(_zscore_series(block["vol_surge_ret_15d"]) * -1.0)
    matrix = pd.concat(parts, axis=1)
    available = matrix.notna().sum(axis=1)
    composite = matrix.fillna(0.0).mean(axis=1)
    return composite.where(available >= 2)


def _phase3_block(
    rows: pd.DataFrame,
    grid: Grid,
    folds: Sequence[Mapping[str, Any]],
    horizon: int = PHASE3_HORIZON,
) -> dict[str, Any]:
    selection: dict[str, list[str]] = {}
    pool_by_day: dict[str, list[str]] = {}
    kept_counts: list[float] = []
    for day, block in rows.groupby("trade_date", sort=True):
        codes = block["code"].astype(str).tolist()
        pool_by_day[str(day)] = codes
        composite = _risk_composite(block)
        usable = composite.dropna()
        if len(usable) < 10:
            selection[str(day)] = codes
            kept_counts.append(1.0)
            continue
        threshold = float(usable.quantile(1.0 - PHASE3_DROP_FRACTION))
        keep_mask = composite.isna() | (composite <= threshold)
        kept = block.loc[keep_mask, "code"].astype(str).tolist()
        if kept:
            selection[str(day)] = kept
            kept_counts.append(len(kept) / max(len(codes), 1))

    kept_cohorts = _cohorts(selection, grid, horizon)
    pool_cohorts = _cohorts(pool_by_day, grid, horizon)
    kept_metrics = _nav_metrics(_nav_from_cohorts(kept_cohorts, horizon, 0.002))
    pool_metrics = _nav_metrics(_nav_from_cohorts(pool_cohorts, horizon, 0.002))
    annual_excess = _diff(
        kept_metrics["annualized_return"], pool_metrics["annualized_return"]
    )
    kept_mdd = _finite_or_none(kept_metrics.get("max_drawdown"))
    pool_mdd = _finite_or_none(pool_metrics.get("max_drawdown"))
    mdd_narrower = (
        kept_mdd is not None and pool_mdd is not None and kept_mdd < pool_mdd
    )

    fold_rows: list[dict[str, Any]] = []
    folds_better = 0
    for fold in folds:
        positions = {
            grid.position[day] for day in fold["dates"] if day in grid.position
        }
        fold_kept = _nav_metrics(
            _nav_from_cohorts(
                {pos: series for pos, series in kept_cohorts.items() if pos in positions},
                horizon,
                0.002,
            )
        )
        fold_pool = _nav_metrics(
            _nav_from_cohorts(
                {pos: series for pos, series in pool_cohorts.items() if pos in positions},
                horizon,
                0.002,
            )
        )
        fold_kept_sharpe = _finite_or_none(fold_kept.get("sharpe"))
        fold_pool_sharpe = _finite_or_none(fold_pool.get("sharpe"))
        better = bool(
            fold_kept_sharpe is not None
            and fold_pool_sharpe is not None
            and fold_kept_sharpe > fold_pool_sharpe
        )
        folds_better += int(better)
        fold_rows.append(
            {
                "fold": fold["name"],
                "kept": fold_kept,
                "pool_ew": fold_pool,
                "sharpe_better": better,
            }
        )

    conditions = [
        {
            "condition": "p3_annual_excess_ge_1_5pp",
            "passed": bool(
                annual_excess is not None
                and annual_excess >= PHASE3_MIN_ANNUAL_EXCESS
            ),
            "detail": {"annualized_excess": annual_excess, "threshold": PHASE3_MIN_ANNUAL_EXCESS},
        },
        {
            "condition": "p3_mdd_narrower",
            "passed": bool(mdd_narrower),
            "detail": {
                "kept_max_drawdown": kept_mdd,
                "pool_max_drawdown": pool_mdd,
            },
        },
        {
            "condition": "p3_fold_sharpe_ge_3_of_4",
            "passed": bool(folds_better >= MIN_FOLD_WINS),
            "detail": {
                "folds_better": folds_better,
                "n_folds": len(folds),
                "required": MIN_FOLD_WINS,
            },
        },
    ]
    return {
        "horizon": horizon,
        "cost": 0.002,
        "drop_fraction": PHASE3_DROP_FRACTION,
        "risk_features": list(RISK_FEATURES),
        "kept_fraction": (float(np.mean(kept_counts)) if kept_counts else None),
        "aggregate": {
            "kept": kept_metrics,
            "pool_ew": pool_metrics,
            "annualized_excess": annual_excess,
        },
        "folds": fold_rows,
        "conditions": conditions,
        "pass": bool(all(item["passed"] for item in conditions)),
    }


# ── 全周期 6 折（v6 对齐，不参与门禁） ───────────────────────────────


def _folds6_report(
    rows: pd.DataFrame,
    prediction: pd.Series,
    horizon: int,
    grid: Grid,
    folds: Sequence[Mapping[str, Any]],
    bench: Mapping[str, Any],
) -> dict[str, Any]:
    scoped = rows.copy()
    scoped["_prediction"] = prediction.reindex(scoped.index).astype("float64")
    scoped = scoped[scoped["_prediction"].notna()]
    per_day: dict[str, list[str]] = {}
    for day, block in scoped.groupby("trade_date", sort=True):
        predictions = {
            str(code): float(value)
            for code, value in zip(block["code"], block["_prediction"])
        }
        ordered = nav_lib.deterministic_order(predictions)
        if ordered:
            per_day[str(day)] = ordered[:50]
    cohorts = _cohorts(per_day, grid, horizon)

    fold_rows: list[dict[str, Any]] = []
    wins = 0
    for fold in folds:
        positions = {
            grid.position[day] for day in fold["dates"] if day in grid.position
        }
        metrics = _nav_metrics(
            _nav_from_cohorts(
                {pos: series for pos, series in cohorts.items() if pos in positions},
                horizon,
                0.002,
            )
        )
        bench_fold = bench["0.002"]["folds"][fold["name"]]
        beats = _beats(metrics, bench_fold["pool_ew"]) or _beats(
            metrics, bench_fold["style_matched_ew"]
        )
        wins += int(beats)
        fold_rows.append(
            {
                "fold": fold["name"],
                "top50": metrics,
                "pool_ew": bench_fold["pool_ew"],
                "style_matched_ew": bench_fold["style_matched_ew"],
                "beats_benchmark": bool(beats),
            }
        )
    return {"folds": fold_rows, "wins": wins}


# ── 主流程 ────────────────────────────────────────────────────────────


def run_phase2(
    panel: pd.DataFrame,
    meta: Mapping[str, Any],
    horizons: Sequence[int],
    phase1_features: Sequence[str],
    phase1_status: Mapping[str, Any],
    config: Mapping[str, Any],
) -> dict[str, Any]:
    grid = _build_grid(panel)
    eligible = panel["eligible"].fillna(False).astype(bool)
    universe = eligible & panel[UNIVERSE_COLUMN].fillna(False).astype(bool)

    oos_start = str(config["oos_start"])
    oos_end = str(config["oos_end"])
    oos_dates = [day for day in grid.calendar if oos_start <= day <= oos_end]
    if len(oos_dates) < MIN_DECILE_ROWS:
        raise ValueError(f"OOS 交易日不足: {len(oos_dates)}")
    folds4, folds4_mode = _quarterly_folds(oos_dates)
    folds6 = _equal_folds(grid.calendar, FOLDS6)
    oos_set = set(oos_dates)
    exposure_columns = ["trade_date", "code", "industry", "ln_float_mv"]
    exposure_columns += [f"r_ex_{horizon}" for horizon in horizons]
    exposure_columns += [feature for feature in RISK_FEATURES if feature not in exposure_columns]
    rows = panel.loc[
        universe & panel["trade_date"].isin(oos_set), exposure_columns
    ].copy()
    rows_full = panel.loc[
        universe, ["trade_date", "code", "industry", "ln_float_mv"]
    ].copy()

    pool_by_day = {
        str(day): block["code"].astype(str).tolist()
        for day, block in rows.groupby("trade_date", sort=True)
    }
    pool_by_day_full = {
        str(day): block["code"].astype(str).tolist()
        for day, block in rows_full.groupby("trade_date", sort=True)
    }

    arm3_scores: pd.Series | None = None

    arm_defs: dict[str, dict[str, Any]] = {
        "arm1": {
            "features": list(V7_FEATURES),
            "status": "active",
            "notes": ["12 维三族全包直通；固定浅层 GBDT，不调参"],
        },
        "arm2": {
            "features": list(phase1_features),
            "status": "active" if len(phase1_features) >= 2 else "skipped",
            "notes": ["Phase 1 selected_features 精简包；同配置浅层 GBDT"],
        },
        "arm3": {
            "features": list(_oriented_features()) + ["B_target_indicator"],
            "status": "active",
            "notes": ["无树规则合成：A/C 方向因子 + B 目标交互指示项，等权截面 z-score"],
        },
    }
    if arm_defs["arm2"]["status"] != "active":
        arm_defs["arm2"]["notes"].append(str(phase1_status.get("reason")))

    arms_out: dict[str, Any] = {}
    bench_by_horizon: dict[str, Any] = {}
    bench6_by_horizon: dict[str, Any] = {}
    folds6_out: dict[str, Any] = {
        "n": len(folds6),
        "definitions": _fold_definitions(folds6),
        "embargo": {str(horizon): horizon for horizon in horizons},
        "label": PRIMARY_LABEL,
        "top_k": 50,
        "cost": 0.002,
        "note": "全周期 6 折仅用于与 v6 横向对齐，不参与 Gate 2 裁决",
        "arms": {},
    }

    for horizon in horizons:
        horizon_key = str(horizon)
        bench_cohorts = {
            "pool": _cohorts(pool_by_day, grid, horizon),
            "style": _style_cohorts(rows, grid, horizon),
        }
        bench_by_horizon[horizon_key] = _bench_block(
            bench_cohorts, folds4, grid, horizon
        )
        bench6_cohorts = {
            "pool": _cohorts(pool_by_day_full, grid, horizon),
            "style": _style_cohorts(rows_full, grid, horizon),
        }
        bench6_by_horizon[horizon_key] = _bench_block(
            bench6_cohorts, folds6, grid, horizon
        )

    for arm_name in ("arm1", "arm2", "arm3"):
        spec = arm_defs[arm_name]
        arm_out: dict[str, Any] = {
            "status": spec["status"],
            "features": spec["features"],
            "model": MODEL_PARAMS if arm_name != "arm3" else None,
            "notes": spec["notes"],
            "horizons": {},
        }
        if spec["status"] != "active":
            arm_out["pass"] = False
            arms_out[arm_name] = arm_out
            continue

        for horizon in horizons:
            horizon_key = str(horizon)
            bench = bench_by_horizon[horizon_key]
            horizon_out: dict[str, Any] = {"folds": [], "labels": {}}
            if arm_name == "arm3":
                if arm3_scores is None:
                    arm3_scores = _arm3_scores(panel, eligible)
                result = _evaluate_arm(
                    rows, arm3_scores, horizon, grid, folds4, bench
                )
                leaf = _leaf_payload(
                    result,
                    horizon,
                    {"fold_training": [], "no_training": True},
                )
                for label in LABELS:
                    horizon_out["labels"][label] = json.loads(
                        json.dumps(_clean(leaf), ensure_ascii=False)
                    )
            else:
                for label in LABELS:
                    label_column = f"{label}_{horizon}"
                    prediction, diagnostics = _fit_predict(
                        panel,
                        grid,
                        spec["features"],
                        label_column,
                        horizon,
                        folds4,
                        eligible,
                    )
                    result = _evaluate_arm(
                        rows, prediction, horizon, grid, folds4, bench
                    )
                    horizon_out["labels"][label] = _leaf_payload(
                        result,
                        horizon,
                        {"fold_training": diagnostics, "no_training": False},
                    )
                horizon_out["folds"] = horizon_out["labels"][PRIMARY_LABEL][
                    "fold_training"
                ]
            arm_out["horizons"][horizon_key] = horizon_out

            # 6 折 v6 对齐（主标签、Top50、0.20%）。
            if arm_name == "arm3":
                if arm3_scores is None:
                    arm3_scores = _arm3_scores(panel, eligible)
                prediction6 = arm3_scores
                diagnostics6: list[dict[str, Any]] = []
            else:
                prediction6, diagnostics6 = _fit_predict(
                    panel,
                    grid,
                    spec["features"],
                    f"{PRIMARY_LABEL}_{horizon}",
                    horizon,
                    folds6,
                    eligible,
                )
            folds6_arm = folds6_out["arms"].setdefault(arm_name, {"horizons": {}})
            folds6_arm["horizons"][horizon_key] = {
                **_folds6_report(
                    rows_full,
                    prediction6,
                    horizon,
                    grid,
                    folds6,
                    bench6_by_horizon[horizon_key],
                ),
                "fold_training": diagnostics6 if arm_name != "arm3" else [],
            }

        arm_out["pass"] = any(
            leaf.get("pass")
            for horizon_block in arm_out["horizons"].values()
            for leaf in horizon_block["labels"].values()
        )
        arms_out[arm_name] = arm_out

    passing: list[str] = []
    for arm_name, arm_out in arms_out.items():
        for horizon_key, horizon_block in arm_out["horizons"].items():
            for label, leaf in horizon_block["labels"].items():
                if leaf.get("pass"):
                    passing.append(f"{arm_name}/{horizon_key}/{label}")

    required_annual = {
        str(horizon): GATE2_COST_MULTIPLE * 0.002 * TRADING_DAYS / float(horizon)
        for horizon in horizons
    }
    gate2 = {
        "pass": bool(passing),
        "passing": passing,
        "criteria": {
            "c1": "扣 0.20% 成本后 Top50 或 Top100 聚合 Sharpe>0 且 Calmar>0",
            "c2": "D10 前2桶、无 D2>D10、95% Bootstrap 下界>0、D10 年化毛超额 >= 1.8×换手成本",
            "c3": ">=3/4 OOS 折 Sharpe+Calmar 同时跑赢至少一套基准、MDD 劣化<=1.5pp、0.30% 成本下正超额",
            "cost_multiple": GATE2_COST_MULTIPLE,
            "required_annual_excess_by_horizon": required_annual,
            "fold_wins_required": MIN_FOLD_WINS,
            "mdd_tolerance": MDD_TOLERANCE,
        },
        "note": "三条硬条件缺一不可；任一 arm/horizon/label 通过即 gate2.pass=true",
    }

    phase3 = _phase3_block(rows, grid, folds4)

    folds4_out = {
        "n": len(folds4),
        "mode": folds4_mode,
        "embargo": {str(horizon): horizon for horizon in horizons},
        "definitions": _fold_definitions(folds4),
        "note": "季度非重叠扩张 OOS 折；每个 fold 仅用起点前 H 个交易日之外的历史训练",
    }

    return {
        "phase": 2,
        "meta": dict(meta),
        "config": dict(config),
        "arms": arms_out,
        "folds4": folds4_out,
        "folds6": folds6_out,
        "gate2": gate2,
        "phase3": phase3,
        "notes": [
            "固定 HistGradientBoostingRegressor(max_depth=3, max_iter=200, learning_rate=0.05, l2_regularization=1.0, random_state=0)，OOS 不调参",
            "4 个非重叠季度扩张 OOS 折，embargo=H；全周期 6 折仅与 v6 横向对齐，不参与门禁",
            "Arm3 不训练任何树模型；Arm2 在 Phase 1 精简包缺失或 <2 维时整臂跳过",
            "H-Tranche 净值：每日部署 1/H 资金、持有 H 日、入场首日扣双边成本；排序 (-pred, code)",
            "净值递推与 nav.tranche_nav 同口径（day=position+k，k=0 扣成本）；>H 个 cohort 逐日滚动，不漏计后续 cohort",
            "年化毛超额口径：H 日 cohort 均值 × 252 / H（Gate 1/2 阈值同尺度，1.8×0.002×252/H）",
            "Style-Matched EW = 行业 × 市值三档，单元格 <5 只跳过，单元格收益等权平均",
            "双流动性门槛：正式 v7 已分别运行 tier_amt65 与 tier_amt130 两次；"
            "每次运行只裁决当前 UNIVERSE_COLUMN，最终报告合并双档；单次运行不得单独宣称双档。",
            "Arm3 B 指示项：高压缩（top 1/3）× 温和冲击（P50–P85）；A/C 方向因子按 NEGATIVE_FEATURES 翻转",
            "Phase 3 独立排雷：H=15，剔除综合风险最差 20%，成本 0.20%，不占用多头名额",
            "截面行业归属为静态 tdxhy.cfg 快照（非历史 PIT）；30m 入场价 14:00 VWAP 代理",
            "全部输出写 data/_replay/**；不触碰生产表、GOT 归档与通知链路",
        ],
    }


# ── 摘要 / 报告 ──────────────────────────────────────────────────────


def _print_summary(payload: Mapping[str, Any]) -> None:
    meta = payload["meta"]
    print("=== GOT v7 Phase 2（2026 Locked OOS） ===")
    print(
        f"panel: {meta.get('panel')} | rows={meta.get('rows')} "
        f"codes={meta.get('codes')} dates={meta.get('dates')} "
        f"oos_days={meta.get('oos_days')}"
    )
    print(
        f"universe: eligible&{UNIVERSE_COLUMN} | oos_rows={meta.get('oos_universe_rows')} "
        f"| folds4={payload['folds4']['mode']} folds6={payload['folds6']['n']}"
    )
    for arm_name, arm in payload["arms"].items():
        if arm.get("status") != "active":
            print(f"[{arm_name}] skipped: {arm.get('notes')}")
            continue
        for horizon_key, horizon_block in arm["horizons"].items():
            for label, leaf in horizon_block["labels"].items():
                conditions = leaf.get("reasons") or []
                flags = " ".join(
                    f"c{idx + 1}={'Y' if item['passed'] else 'N'}"
                    for idx, item in enumerate(conditions)
                )
                print(
                    f"[{arm_name} H={horizon_key} {label}] "
                    f"Gate2 {'PASS' if leaf.get('pass') else 'FAIL'} | {flags}"
                )
    gate2 = payload["gate2"]
    print(
        f"Gate 2: {'PASS' if gate2['pass'] else 'FAIL'} "
        f"({len(gate2['passing'])} passing configs)"
    )
    phase3 = payload["phase3"]
    aggregate = phase3["aggregate"]
    excess = aggregate["annualized_excess"]
    excess_text = f"{excess * 100:.2f}pp" if excess is not None else "None"
    kept_fraction = phase3.get("kept_fraction")
    kept_text = f"{kept_fraction:.2%}" if kept_fraction is not None else "None"
    print(
        f"Phase 3: {'PASS' if phase3['pass'] else 'FAIL'} | "
        f"annualized excess={excess_text} | "
        f"kept={kept_text} | "
        f"MDD kept={aggregate['kept']['max_drawdown']} "
        f"pool={aggregate['pool_ew']['max_drawdown']}"
    )


def _render_report(payload: Mapping[str, Any]) -> str:
    meta = payload["meta"]
    config = payload["config"]
    lines = [
        "# GOT v7 Phase 2 OOS 审计摘要",
        "",
        f"- 面板：`{meta.get('panel')}`（{meta.get('rows')} 行 / {meta.get('codes')} 只 / {meta.get('dates')} 日）",
        f"- OOS：`{config['oos_start']} ~ {config['oos_end']}`，{meta.get('oos_days')} 个交易日",
        f"- 折叠：4 折 `{payload['folds4']['mode']}`（embargo=H）；全周期 6 折仅 v6 对齐",
        f"- Gate 2：**{'PASS' if payload['gate2']['pass'] else 'FAIL'}**",
        f"- Phase 3：**{'PASS' if payload['phase3']['pass'] else 'FAIL'}**",
        "",
        "## Gate 2 明细",
        "",
        "| Arm | H | Label | Pass | 失败条件 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for arm_name, arm in payload["arms"].items():
        if arm.get("status") != "active":
            lines.append(f"| {arm_name} | - | - | skip | {arm.get('notes')} |")
            continue
        for horizon_key, horizon_block in arm["horizons"].items():
            for label, leaf in horizon_block["labels"].items():
                failed = [
                    item["condition"]
                    for item in leaf.get("reasons") or []
                    if not item["passed"]
                ]
                lines.append(
                    f"| {arm_name} | {horizon_key} | {label} | "
                    f"{'PASS' if leaf.get('pass') else 'FAIL'} | "
                    f"{', '.join(failed) if failed else '-'} |"
                )
    phase3 = payload["phase3"]
    aggregate = phase3["aggregate"]
    excess = aggregate["annualized_excess"]
    kept_fraction = phase3.get("kept_fraction")
    kept_text = f"{kept_fraction:.2%}" if kept_fraction is not None else "None"
    lines += [
        "",
        "## Phase 3 独立排雷（H=15）",
        "",
        f"- 剔除比例：{phase3['drop_fraction']:.0%}（实际保留 {kept_text}）",
        f"- 年化超额：{f'{excess * 100:.2f}pp' if excess is not None else 'None'}（门槛 +1.5pp）",
        f"- MDD：kept {aggregate['kept']['max_drawdown']} / pool {aggregate['pool_ew']['max_drawdown']}",
        f"- 折内 Sharpe 占优：{[row['sharpe_better'] for row in phase3['folds']]}",
        "",
        "## 关键配置",
        "",
        f"- 模型：`{json.dumps(config['model'], ensure_ascii=False)}`（不调参）",
        f"- 成本：{config['costs']}；Top-K：{config['top_ks']}",
        f"- 宇宙：`{config['universe']}`",
        f"- 主/次标签：`{config['labels']['primary']}` / `{config['labels']['secondary']}`",
        "",
        "## 口径披露",
        "",
    ]
    lines += [f"- {note}" for note in payload["notes"]]
    return "\n".join(lines) + "\n"


# ── CLI ───────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GOT v7 Phase 2：2026 Locked OOS 三臂对照 + 独立排雷（离线，零 LLM）"
    )
    parser.add_argument("--panel", default=DEFAULT_PANEL)
    parser.add_argument("--phase1", default=DEFAULT_PHASE1)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--oos-start", default=DEFAULT_OOS_START)
    parser.add_argument("--oos-end", default=DEFAULT_OOS_END)
    parser.add_argument("--horizons", default=DEFAULT_HORIZONS)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)

    panel_path = _resolve(args.panel)
    phase1_path = _resolve(args.phase1)
    out_path = _resolve(args.out)
    report_path = _resolve(args.report) if args.report else None

    if not panel_path.exists():
        print(f"[ERROR] 面板不存在: {panel_path}", file=sys.stderr)
        return 2
    if args.oos_start > args.oos_end:
        print("[ERROR] --oos-start 晚于 --oos-end", file=sys.stderr)
        return 2
    try:
        horizons = _parse_horizons(args.horizons)
    except (ValueError, argparse.ArgumentTypeError) as exc:
        print(f"[ERROR] --horizons 无效: {exc}", file=sys.stderr)
        return 2

    try:
        panel = _load_panel(panel_path, horizons)
        phase1_features, phase1_status = _load_phase1_selection(phase1_path)
        eligible = panel["eligible"].fillna(False).astype(bool)
        universe = eligible & panel[UNIVERSE_COLUMN].fillna(False).astype(bool)
        universe_130 = eligible & panel["tier_amt130"].fillna(False).astype(bool)
        oos_set = {
            day
            for day in panel["trade_date"].unique()
            if args.oos_start <= day <= args.oos_end
        }
        meta = {
            "panel": str(panel_path),
            "rows": int(len(panel)),
            "codes": int(panel["code"].nunique()),
            "dates": int(panel["trade_date"].nunique()),
            "eligible_rows": int(eligible.sum()),
            "universe_rows": int(universe.sum()),
            "universe_amt130_rows": int(universe_130.sum()),
            "oos_universe_rows": int(
                (universe & panel["trade_date"].isin(oos_set)).sum()
            ),
            "oos_amt130_rows": int(
                (universe_130 & panel["trade_date"].isin(oos_set)).sum()
            ),
            "oos_days": len(sorted(oos_set)),
            "horizons": list(horizons),
            "phase1": dict(phase1_status),
        }
        config = {
            "oos_start": args.oos_start,
            "oos_end": args.oos_end,
            "folds4": FOLDS4,
            "folds6": FOLDS6,
            "embargo": "H trading days (training labels end before fold start)",
            "model": MODEL_PARAMS,
            "costs": list(COSTS),
            "top_ks": list(TOP_KS),
            "gate_top_ks": list(GATE_TOP_KS),
            "universe": f"eligible & {UNIVERSE_COLUMN}",
            "universe_sensitivity": {
                "primary_gate": "tier_amt65",
                "tier_amt130": {
                    "status": "paired_run",
                    "note": "正式 v7 已用同一 Phase 2 脚本分别运行 tier_amt65 与 tier_amt130；"
                            "本 JSON 的 universe 字段标明本档，最终报告合并双档。",
                },
            },
            "train_universe": "eligible & label notna",
            "labels": {"primary": PRIMARY_LABEL, "secondary": SECONDARY_LABEL},
            "decile_min_rows": MIN_DECILE_ROWS,
            "min_train_rows": MIN_TRAIN_ROWS,
            "bootstrap": {
                "resamples": BOOTSTRAP_RESAMPLES,
                "seed": BOOTSTRAP_SEED,
                "ci": 0.95,
            },
            "gate2": {
                "cost_multiple": GATE2_COST_MULTIPLE,
                "fold_wins_required": MIN_FOLD_WINS,
                "mdd_tolerance": MDD_TOLERANCE,
            },
            "phase3": {
                "horizon": PHASE3_HORIZON,
                "drop_fraction": PHASE3_DROP_FRACTION,
                "cost": 0.002,
                "min_annual_excess": PHASE3_MIN_ANNUAL_EXCESS,
                "risk_features": list(RISK_FEATURES),
            },
            "style_match": {
                "industry_x_size_buckets": 3,
                "min_pool": STYLE_MIN_POOL,
                "min_cell": STYLE_MIN_CELL,
            },
            "annualized_convention": "mean H-day cohort excess × 252 / H",
        }
        payload = run_phase2(
            panel,
            meta,
            horizons,
            phase1_features,
            phase1_status,
            config,
        )
        _atomic_write_json(out_path, payload)
        if report_path is not None:
            _atomic_write_text(report_path, _render_report(payload))
        _print_summary(payload)
        print(f"输出: {out_path}")
        if report_path is not None:
            print(f"报告: {report_path}")
        return 0
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
