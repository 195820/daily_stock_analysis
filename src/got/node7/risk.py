# -*- coding: utf-8 -*-
"""Node 7 v2.0 账户总控与风险计划。

本模块只消费账户快照 dict 与 UnifiedContext 的少数已隔离字段（最终仓位上限、
市场状态、可操作板块），纯本地计算，不读写数据库、不发起网络或 LLM 调用。

职责：
- ``merge_positions``：全账户持仓合并视图（旧 ``_all_positions`` 语义）；
- ``estimate_current_drawdown``：按持仓成本/市值估算当前回撤；
- ``apply_drawdown_scaling``：回撤分级缩放仓位上限（含 20% 下限、不抬高上限）；
- ``apply_position_buffer``：跨日目标仓位无交易缓冲带（Carver / Gârleanu-Pedersen）；
- ``build_risk_plan``：装配 ``PortfolioRiskAssessment`` 与买入冻结判定；
- ``compute_buy_budget``：仅用现金与目标仓位缺口计算买入预算（不含卖出回款）。

所有函数对异常快照 fail-open：无效字段回退 0，绝不抛出。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Optional

from src.got.schemas import PortfolioRiskAssessment

# 体制硬止损：bear 更严（-5%），transition -7%，bull 更宽（-10%）
STOP_LOSS_BY_REGIME: dict[str, float] = {
    "bear": -0.05,
    "transition": -0.07,
    "bull": -0.10,
}

# 个股 / 单板块硬上限（占总权益比例）
MAX_SINGLE_STOCK_PCT = 0.15
MAX_SINGLE_BOARD_PCT = 0.30

# 回撤缩放后的仓位下限（不高于基础上限）
DRAWDOWN_FLOOR = 0.20

# 无交易缓冲带（Carver / Gârleanu-Pedersen）：目标仓位偏离前日超过半宽才调至带边缘
POSITION_BUFFER_WIDTH = 0.08
POSITION_BUFFER_ENV_KEY = "GOT_NODE7_POSITION_BUFFER"

# 持续超配渐进降仓：市值 > 2x 有效仓位上限，连续 3 日后开始按 10%/日递减，累计上限 30%
OVERWEIGHT_MULTIPLE = 2.0
OVERWEIGHT_STREAK_DAYS = 3
OVERWEIGHT_TRIM_STEP = 0.10
OVERWEIGHT_TRIM_CAP = 0.30
RISK_STATE_PATH = "data/got_node7/risk_state.json"
RISK_STATE_ENV_KEY = "GOT_NODE7_RISK_STATE_PATH"

_DEFAULT_REGIME = "transition"
_DEFAULT_RISK_BUDGET = 0.05


@dataclass(frozen=True)
class RiskPlan:
    """Node 7 风险总控产物：风险评估 + 后续选股/配仓所需约束。"""

    assessment: PortfolioRiskAssessment
    regime: str
    stop_loss_threshold: float
    max_single_stock_pct: float
    max_single_board_pct: float
    total_equity: float
    total_market_value: float
    total_cash: float
    current_position_ratio: float
    buy_frozen: bool
    equity_valid: bool
    warnings: tuple[str, ...]
    overweight_days: int = 0
    overweight_de_risk: bool = False
    overweight_trim_fraction: float = 0.0


# ── 基础数值工具 ──


def _to_float(value: Any, default: float = 0.0) -> float:
    """宽松转 float：None/非法/非有限值回退 default。"""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(result):
        return default
    return result


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """兼容 Pydantic 模型与 dict 的字段读取。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _get_regime(unified: Any) -> str:
    """市场状态：bull / transition / bear，非法值回退 transition。"""
    market_regime = _field(unified, "market_regime")
    regime = _field(market_regime, "regime")
    if isinstance(regime, str) and regime in STOP_LOSS_BY_REGIME:
        return regime
    return _DEFAULT_REGIME


def _get_position_limit(unified: Any) -> float:
    """最终仓位上限：clamp 到 [0, 1]，非有限值按 0 处理。"""
    raw = _to_float(_field(unified, "final_position_limit"), 0.0)
    return min(1.0, max(0.0, raw))


def _get_risk_budget(unified: Any) -> float:
    """风险预算：沿用旧公式 0.03 + (risk_budget-0.2)*0.05/0.6，缺失回退 0.05。"""
    market_regime = _field(unified, "market_regime")
    if market_regime is None:
        return _DEFAULT_RISK_BUDGET
    raw_value = _field(market_regime, "risk_budget")
    try:
        raw = float(raw_value)
    except (TypeError, ValueError):
        return _DEFAULT_RISK_BUDGET
    if not math.isfinite(raw):
        return _DEFAULT_RISK_BUDGET
    return 0.03 + (raw - 0.2) * 0.05 / 0.6


# ── 持仓合并与回撤 ──


def merge_positions(portfolio: dict) -> list[dict]:
    """全账户持仓合并视图。

    语义与旧 ``PortfolioDecisionNode._all_positions`` 一致：按账户顺序遍历，
    同一 symbol 先出现者胜出；跳过空 symbol 与非 dict 行。
    """
    if not isinstance(portfolio, dict):
        return []

    merged: list[dict] = []
    seen: set[str] = set()
    accounts = portfolio.get("accounts") or []
    if not isinstance(accounts, (list, tuple)):
        return []
    for account in accounts:
        if not isinstance(account, dict):
            continue
        positions = account.get("positions") or []
        if not isinstance(positions, (list, tuple)):
            continue
        for pos in positions:
            if not isinstance(pos, dict):
                continue
            symbol = str(pos.get("symbol") or "").strip()
            if not symbol:
                continue
            if symbol in seen:
                continue
            seen.add(symbol)
            merged.append(pos)
    return merged


def estimate_current_drawdown(portfolio: dict) -> float:
    """按合并持仓的成本/市值估算当前回撤（旧公式）。

    ``profit_ratio = (市值 - 成本) / 成本``；盈利时回撤为 0。
    权益无效、无持仓或成本<=0 时返回 0。
    """
    if not isinstance(portfolio, dict):
        return 0.0

    try:
        total_equity = _to_float(portfolio.get("total_equity"), 0.0)
        if total_equity <= 0:
            return 0.0

        positions = merge_positions(portfolio)
        if not positions:
            return 0.0

        total_cost = sum(
            _to_float(p.get("avg_cost"), 0.0) * _to_float(p.get("quantity"), 0.0)
            for p in positions
        )
        total_market_value = sum(
            _to_float(p.get("last_price"), 0.0) * _to_float(p.get("quantity"), 0.0)
            for p in positions
        )
        if total_cost <= 0:
            return 0.0

        profit_ratio = (total_market_value - total_cost) / total_cost
        if not math.isfinite(profit_ratio):
            return 0.0
        return max(0.0, -profit_ratio)
    except Exception:  # 无效快照不应影响主流程
        return 0.0


def apply_drawdown_scaling(current_drawdown: float, base_position: float) -> float:
    """回撤分级缩放仓位上限（旧分档 + 20% 下限约束）。

    分档：0–5% ×1.0；5–10% 1.0→0.75；10–15% 0.75→0.5；>15% ×0.5。
    结果取 ``min(base, max(DRAWDOWN_FLOOR, base*multiplier))``：
    - 基础上限为 0 时保持 0；
    - 缩放只降不升，不会把上限抬到 20%。
    """
    base = _to_float(base_position, 0.0)
    if base <= 0:
        return 0.0

    drawdown = _to_float(current_drawdown, 0.0)
    if drawdown < 0.05:
        multiplier = 1.0
    elif drawdown < 0.10:
        progress = (drawdown - 0.05) / 0.05
        multiplier = 1.0 - progress * 0.25
    elif drawdown < 0.15:
        progress = (drawdown - 0.10) / 0.05
        multiplier = 0.75 - progress * 0.25
    else:
        multiplier = 0.5

    scaled = base * multiplier
    return min(base, max(DRAWDOWN_FLOOR, scaled))


# ── 风险计划装配 ──


def _build_sector_exposure_limits(unified: Any) -> dict[str, float]:
    """可操作板块的单板块敞口上限（统一 30%）。"""
    limits: dict[str, float] = {}
    sectors = _field(unified, "confirmed_sectors") or []
    if not isinstance(sectors, (list, tuple)):
        return limits
    for sector in sectors:
        classification = _field(sector, "classification")
        if classification != "actionable":
            continue
        name = str(_field(sector, "sector_name") or "").strip()
        if not name:
            continue
        limits[name] = max(limits.get(name, 0.0), MAX_SINGLE_BOARD_PCT)
    return limits


def _resolve_risk_state_path(state_path: Optional[str | Path]) -> Path:
    """状态文件路径：显式参数 > 环境变量覆盖 > 默认仓内路径。"""
    if state_path is not None:
        return Path(state_path)
    env_value = os.environ.get(RISK_STATE_ENV_KEY)
    if isinstance(env_value, str) and env_value.strip():
        return Path(env_value.strip())
    return Path(RISK_STATE_PATH)


def get_position_buffer_width() -> float:
    """读取无交易缓冲带半宽（环境变量覆盖，<=0 表示关闭，默认 0.08）。"""
    raw = os.environ.get(POSITION_BUFFER_ENV_KEY)
    if raw is None or not raw.strip():
        return POSITION_BUFFER_WIDTH
    try:
        value = float(raw.strip())
    except ValueError:
        return POSITION_BUFFER_WIDTH
    if not math.isfinite(value):
        return POSITION_BUFFER_WIDTH
    return max(0.0, min(0.5, value))


def apply_position_buffer(
    target_limit: float,
    prev_limit: Optional[float],
    buffer_width: float = POSITION_BUFFER_WIDTH,
) -> float:
    """目标仓位无交易缓冲带：偏离超过 buffer_width 时才调整至带边缘。

    - target_limit <= 0.0（硬停机/失败）直接穿透，不缓冲；
    - prev_limit 缺失或 buffer_width <= 0 时原样返回。
    """
    target = min(1.0, max(0.0, _to_float(target_limit, 0.0)))
    if (
        target <= 0.0
        or prev_limit is None
        or not math.isfinite(buffer_width)
        or buffer_width <= 0.0
    ):
        return target
    prev = min(1.0, max(0.0, _to_float(prev_limit, target)))
    if target > prev + buffer_width:
        return min(1.0, max(0.0, target - buffer_width))
    if target < prev - buffer_width:
        return min(1.0, max(0.0, target + buffer_width))
    return prev


def _parse_optional_limit(raw_value: Any) -> Optional[float]:
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        return None
    val = float(raw_value)
    if not math.isfinite(val) or val < 0.0 or val > 1.0:
        return None
    return val


def _load_risk_state(path: Path, as_of: date) -> Optional[dict[str, Any]]:
    """读取跨日风控状态（超配天数 + 缓冲仓位）；任何异常/未来日期 fail-open。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    stored_as_of = raw.get("as_of")
    if not isinstance(stored_as_of, str):
        return None
    try:
        stored_date = date.fromisoformat(stored_as_of.strip())
    except ValueError:
        return None
    if stored_date > as_of:
        return None
    streak_raw = raw.get("streak")
    if isinstance(streak_raw, bool) or not isinstance(streak_raw, (int, float)):
        return None
    streak_float = float(streak_raw)
    if not math.isfinite(streak_float) or streak_float < 0 or streak_float != int(streak_float):
        return None
    return {
        "as_of": stored_date,
        "streak": int(streak_float),
        "buffered_position_limit": _parse_optional_limit(raw.get("buffered_position_limit")),
        "prev_buffered_position_limit": _parse_optional_limit(
            raw.get("prev_buffered_position_limit")
        ),
    }


def _save_risk_state(
    path: Path,
    as_of: date,
    streak: int,
    *,
    buffered_position_limit: Optional[float] = None,
    prev_buffered_position_limit: Optional[float] = None,
) -> None:
    """原子落盘风控状态（streak + 缓冲仓位；临时文件 + os.replace）；失败静默忽略。"""
    tmp_path: Optional[Path] = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        payload: dict[str, Any] = {"as_of": as_of.isoformat(), "streak": streak}
        if buffered_position_limit is not None:
            payload["buffered_position_limit"] = round(float(buffered_position_limit), 4)
        if prev_buffered_position_limit is not None:
            payload["prev_buffered_position_limit"] = round(
                float(prev_buffered_position_limit), 4
            )
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


def build_risk_plan(
    unified: Any,
    portfolio: dict,
    *,
    as_of: Optional[date] = None,
    state_path: Optional[str | Path] = None,
) -> RiskPlan:
    """装配 Node 7 风险计划。

    - 权益无效（缺失/<=0/非有限）时不缩放回撤，并给出告警；
    - 当前市值超过有效仓位上限 -> 买入冻结（``buy_frozen``）；
    - 提供 ``as_of`` 时应用目标仓位无交易缓冲带、追踪持续超配天数并 progressive 降仓；
      未提供时不做任何文件 IO；
    - 无效快照一律 fail-open，不抛出。
    """
    if not isinstance(portfolio, dict):
        portfolio = {}

    total_equity = _to_float(portfolio.get("total_equity"), 0.0)
    total_market_value = _to_float(portfolio.get("total_market_value"), 0.0)
    total_cash = _to_float(portfolio.get("total_cash"), 0.0)
    equity_valid = math.isfinite(total_equity) and total_equity > 0

    regime = _get_regime(unified)
    stop_loss_threshold = STOP_LOSS_BY_REGIME.get(regime, STOP_LOSS_BY_REGIME[_DEFAULT_REGIME])
    raw_base_position_limit = _get_position_limit(unified)

    # 跨日风控状态（仅在提供 as_of 时读取；含无交易缓冲带与持续超配天数）
    resolved_state_path: Optional[Path] = None
    loaded_risk_state: Optional[dict[str, Any]] = None
    prev_buffered_limit: Optional[float] = None
    base_position_limit = raw_base_position_limit
    if as_of is not None:
        resolved_state_path = _resolve_risk_state_path(state_path)
        loaded_risk_state = _load_risk_state(resolved_state_path, as_of)
        if loaded_risk_state is not None:
            if loaded_risk_state["as_of"] == as_of:
                # 同日重跑幂等：沿用昨日基线
                prev_buffered_limit = loaded_risk_state.get("prev_buffered_position_limit")
            else:
                prev_buffered_limit = loaded_risk_state.get("buffered_position_limit")
        buffer_width = get_position_buffer_width()
        base_position_limit = apply_position_buffer(
            raw_base_position_limit, prev_buffered_limit, buffer_width
        )

    warnings: list[str] = []
    if bool(portfolio.get("default_cash")):
        warnings.append(
            str(
                portfolio.get("default_cash_note")
                or "账户无持仓且资金<=0，使用默认资金 10 万元"
            )
        )
    if equity_valid:
        current_drawdown = estimate_current_drawdown(portfolio)
        effective_position_limit = apply_drawdown_scaling(
            current_drawdown, base_position_limit
        )
    else:
        current_drawdown = 0.0
        effective_position_limit = base_position_limit
        warnings.append("账户权益<=0或净值快照异常，回撤缩放回退为无缩放")

    if equity_valid:
        raw_position_ratio = total_market_value / total_equity
        if not math.isfinite(raw_position_ratio) or raw_position_ratio < 0:
            raw_position_ratio = 0.0
    else:
        raw_position_ratio = 0.0
    current_position_ratio = min(1.0, raw_position_ratio)

    # 买入冻结：当前市值已超过有效仓位上限对应的目标市值
    limit_value = effective_position_limit * total_equity if equity_valid else 0.0
    buy_frozen = bool(equity_valid and total_market_value > limit_value)
    if buy_frozen:
        warnings.append("当前市值超过有效仓位上限，买入冻结")
    if equity_valid and current_drawdown > 0.05:
        warnings.append(
            f"当前回撤 {current_drawdown:.1%} > 5%，仓位上限已按回撤分级缩放"
        )

    # 持续超配追踪：市值 > OVERWEIGHT_MULTIPLE * 有效上限 * 权益
    overweight_target = OVERWEIGHT_MULTIPLE * effective_position_limit * total_equity
    is_overweight = bool(equity_valid and total_market_value > overweight_target)
    overweight_days = 0
    overweight_de_risk = False
    overweight_trim_fraction = 0.0
    if as_of is not None and resolved_state_path is not None:
        if not is_overweight:
            overweight_days = 0
        elif loaded_risk_state is None:
            overweight_days = 1
        else:
            stored_date = loaded_risk_state["as_of"]
            previous_streak = loaded_risk_state["streak"]
            if stored_date == as_of:
                overweight_days = previous_streak if previous_streak > 0 else 1
            else:
                overweight_days = previous_streak + 1 if previous_streak > 0 else 1
        overweight_de_risk = overweight_days >= OVERWEIGHT_STREAK_DAYS
        if overweight_de_risk:
            overweight_trim_fraction = min(
                OVERWEIGHT_TRIM_CAP,
                OVERWEIGHT_TRIM_STEP * (overweight_days - OVERWEIGHT_STREAK_DAYS + 1),
            )
        _save_risk_state(
            resolved_state_path,
            as_of,
            overweight_days,
            buffered_position_limit=base_position_limit,
            prev_buffered_position_limit=prev_buffered_limit,
        )
    if is_overweight:
        overweight_warning = (
            f"当前市值超过有效仓位上限的 {OVERWEIGHT_MULTIPLE:.0f} 倍"
        )
        if as_of is not None:
            overweight_warning += f"（连续第 {overweight_days} 个交易日）"
        if overweight_de_risk:
            overweight_warning += (
                f"，启动渐进降仓 {overweight_trim_fraction:.0%}"
            )
        warnings.append(overweight_warning)

    sector_exposure_limits = _build_sector_exposure_limits(unified)
    risk_budget = _get_risk_budget(unified)

    constraint_parts = [
        f"市场状态={regime}",
        f"有效仓位上限 {effective_position_limit:.0%}",
        f"当前仓位 {current_position_ratio:.0%}",
        f"止损线 {stop_loss_threshold:.0%}",
        f"单股上限 {MAX_SINGLE_STOCK_PCT:.0%}",
        f"单板块上限 {MAX_SINGLE_BOARD_PCT:.0%}",
        f"单笔风险预算 {risk_budget:.1%}（派生展示值，当前未接线）",
    ]
    if abs(base_position_limit - raw_base_position_limit) > 1e-4:
        constraint_parts.insert(
            2,
            f"缓冲带平滑 {raw_base_position_limit:.0%}→{base_position_limit:.0%}",
        )
    if equity_valid and current_drawdown > 0.05:
        constraint_parts.insert(
            2,
            f"回撤保护 {current_drawdown:.1%}→缩放后 {effective_position_limit:.0%}",
        )
    if buy_frozen:
        constraint_parts.append(
            f"买入冻结：当前市值 {total_market_value:,.0f} 超过上限目标 {limit_value:,.0f}"
        )
    if overweight_de_risk:
        constraint_parts.append(
            f"持续超配降仓：连续 {overweight_days} 日，减仓比例 {overweight_trim_fraction:.0%}"
        )
    if portfolio.get("default_cash"):
        constraint_parts.append(
            str(
                portfolio.get("default_cash_note")
                or "账户无持仓且资金<=0，使用默认资金 10 万元"
            )
        )
    if not equity_valid:
        constraint_parts.append("权益快照无效：不做回撤缩放与仓位判定")
    constraint_reasoning = "，".join(constraint_parts)

    assessment = PortfolioRiskAssessment(
        position_limit=effective_position_limit,
        current_position_ratio=current_position_ratio,
        raw_position_ratio=round(raw_position_ratio, 4),
        stop_loss_threshold=stop_loss_threshold,
        sector_exposure_limits=sector_exposure_limits,
        risk_budget=risk_budget,
        constraint_reasoning=constraint_reasoning,
    )

    return RiskPlan(
        assessment=assessment,
        regime=regime,
        stop_loss_threshold=stop_loss_threshold,
        max_single_stock_pct=MAX_SINGLE_STOCK_PCT,
        max_single_board_pct=MAX_SINGLE_BOARD_PCT,
        total_equity=total_equity,
        total_market_value=total_market_value,
        total_cash=total_cash,
        current_position_ratio=current_position_ratio,
        buy_frozen=buy_frozen,
        equity_valid=equity_valid,
        warnings=tuple(warnings),
        overweight_days=overweight_days,
        overweight_de_risk=overweight_de_risk,
        overweight_trim_fraction=overweight_trim_fraction,
    )


def compute_buy_budget(plan: RiskPlan) -> float:
    """计算当日买入预算。

    仅使用现有现金与目标仓位缺口（不含卖出回款）：
    ``max(0, min(position_limit*equity - market_value, total_cash))``。
    权益无效或买入冻结时返回 0。
    """
    if not plan.equity_valid or plan.buy_frozen:
        return 0.0

    equity = _to_float(plan.total_equity, 0.0)
    market_value = _to_float(plan.total_market_value, 0.0)
    cash = _to_float(plan.total_cash, 0.0)
    if equity <= 0:
        return 0.0

    target_value = plan.assessment.position_limit * equity
    if not math.isfinite(target_value):
        return 0.0
    gap = target_value - market_value
    return max(0.0, min(gap, cash))


def apply_overweight_trim(decisions: Any, risk: Any) -> list[Any]:
    """持续超配渐进降仓：仅把 HOLD 持仓按整手减仓，其余动作与顺序保持不变。"""
    decision_list = list(decisions)
    if not getattr(risk, "overweight_de_risk", False):
        return decision_list
    trim_fraction = _to_float(getattr(risk, "overweight_trim_fraction", 0.0), 0.0)
    if trim_fraction <= 0:
        return decision_list

    trimmed: list[Any] = []
    for decision in decision_list:
        action = getattr(decision, "action", None)
        if not isinstance(action, str) or action.strip().upper() != "HOLD":
            trimmed.append(decision)
            continue
        quantity = getattr(decision, "quantity", 0)
        if isinstance(quantity, bool):
            trimmed.append(decision)
            continue
        try:
            quantity_value = float(quantity)
        except (TypeError, ValueError):
            trimmed.append(decision)
            continue
        if not math.isfinite(quantity_value) or quantity_value <= 0:
            trimmed.append(decision)
            continue
        reduce_qty = math.floor(quantity_value * trim_fraction / 100 + 1e-9) * 100
        if reduce_qty <= 0 or reduce_qty >= quantity_value:
            trimmed.append(decision)
            continue
        target_qty = int(quantity_value) - reduce_qty
        original_reason = str(getattr(decision, "reason", "") or "").strip()
        trim_reason = (
            f"连续超配降仓 {trim_fraction:.0%}：减仓 {reduce_qty} 股，"
            f"保留 {target_qty} 股"
        )
        reason = f"{original_reason}；{trim_reason}" if original_reason else trim_reason
        trimmed.append(
            replace(
                decision,
                action="REDUCE",
                reason_code="overweight_trim",
                reason=reason,
                freeze_add=True,
                reduce_quantity=reduce_qty,
                target_quantity=target_qty,
            )
        )
    return trimmed
