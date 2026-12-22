# -*- coding: utf-8 -*-
"""Node 6 v5-defensive policy（唯一核心）。

v2/v3 双轨已退役：`src/got/node6/v5_defensive.py` + `semantic_verify.py` +
`regime.py` 是 Node 6 的唯一实现。本模块只保留 v5 冻结参数，不再解析核心
版本环境变量，也不再维护 veto_pack / select_n 等 v3 回测待冻结字段。

`load_node6_v5_policy()` 恒返回 requested=effective=`v5_defensive`。
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Mapping, Optional

POLICY_VERSION_V5_DEFENSIVE = "v5_defensive"
STEP5_CAP_ENV = "GOT_NODE6_V5_STEP5_CAP"
DEFAULT_STEP5_PROBING_CAP = 12
ACTIONABLE_CAP_ENV = "GOT_NODE6_V5_ACTIONABLE_CAP"
DEFAULT_ACTIONABLE_CAP = 8


@dataclass(frozen=True)
class Node6V5Policy:
    """v5-defensive 机制参数（工程冻结值，不做收益网格调参）。"""

    policy_version: str = POLICY_VERSION_V5_DEFENSIVE
    requested_core: str = POLICY_VERSION_V5_DEFENSIVE
    effective_core: str = POLICY_VERSION_V5_DEFENSIVE

    # ── 板块供给分类 ──
    family_cap: int = 2
    min_healthy_members: int = 3
    dormant_share_pct: float = 0.30
    distribution_risk_limit: float = 0.35
    crowded_turnover_pct: float = 0.90

    # ── 证据门槛（v3 遗留：D4 起不再作为 Step 5 准入门槛，仅保留快照兼容）──
    actionable_evidence_floor: float = 0.55
    ice_point_evidence_floor: float = 0.70
    wake_min_confidence: float = 0.70
    wake_min_impact: int = 2
    negative_min_confidence: float = 0.70

    # ── Step 5 准入：第二梯队（active_core probing）确定性上限（D4）──
    step5_probing_cap: int = DEFAULT_STEP5_PROBING_CAP
    # ── 核验后最终 actionable 封顶（0 表示不封顶；超出部分按排序落 watch）──
    actionable_cap: int = DEFAULT_ACTIONABLE_CAP

    # ── 证据包原语参数（v3 遗留；v5 选择层不再调用 evidence package）──
    evidence_missing_value: float = 0.5
    evidence_min_match_confidence: float = 0.75
    evidence_coverage_floor: float = 0.0

    # ── 仓位（沿用 v3 公式）──
    position_cap: float = 0.8
    transition_penalty: float = 0.8
    transition_penalty_min_count: int = 5
    position_missing_fallback: float = 0.5

    def snapshot(self) -> dict:
        """归档快照（全部标量，可直接 json.dump）。"""
        return asdict(self)


def _read_int(
    env: Mapping[str, str],
    key: str,
    default: int,
    *,
    minimum: int = 0,
) -> int:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


def load_node6_v5_policy(env: Optional[Mapping[str, str]] = None) -> Node6V5Policy:
    """构造 v5 policy；requested/effective 恒为 `v5_defensive`。

    `env` 缺省读 `os.environ`；消费 `GOT_NODE6_V5_STEP5_CAP`（默认 12）
    与 `GOT_NODE6_V5_ACTIONABLE_CAP`（默认 8，0 表示不封顶）。
    """
    source: Mapping[str, str] = os.environ if env is None else env
    return Node6V5Policy(
        requested_core=POLICY_VERSION_V5_DEFENSIVE,
        effective_core=POLICY_VERSION_V5_DEFENSIVE,
        step5_probing_cap=_read_int(
            source, STEP5_CAP_ENV, DEFAULT_STEP5_PROBING_CAP,
        ),
        actionable_cap=_read_int(
            source, ACTIONABLE_CAP_ENV, DEFAULT_ACTIONABLE_CAP,
        ),
    )


__all__ = [
    "ACTIONABLE_CAP_ENV",
    "DEFAULT_ACTIONABLE_CAP",
    "DEFAULT_STEP5_PROBING_CAP",
    "POLICY_VERSION_V5_DEFENSIVE",
    "STEP5_CAP_ENV",
    "Node6V5Policy",
    "load_node6_v5_policy",
]
