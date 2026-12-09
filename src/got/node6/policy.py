# -*- coding: utf-8 -*-
"""Node 6 v5-defensive policy（唯一核心）。

v2/v3 双轨已退役：`src/got/node6/v5_defensive.py` + `semantic_verify.py` +
`regime.py` 是 Node 6 的唯一实现。本模块只保留 v5 冻结参数，不再解析核心
版本环境变量，也不再维护 veto_pack / select_n 等 v3 回测待冻结字段。

`load_node6_v5_policy()` 恒返回 requested=effective=`v5_defensive`。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Mapping, Optional

POLICY_VERSION_V5_DEFENSIVE = "v5_defensive"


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

    # ── 证据门槛（去配额；冰点抬门槛，允许 0 actionable）──
    actionable_evidence_floor: float = 0.55
    ice_point_evidence_floor: float = 0.70
    wake_min_confidence: float = 0.70
    wake_min_impact: int = 2
    negative_min_confidence: float = 0.70

    # ── 证据包（复用 v3 原语）──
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


def load_node6_v5_policy(env: Optional[Mapping[str, str]] = None) -> Node6V5Policy:
    """构造 v5 policy；requested/effective 恒为 `v5_defensive`。

    `env` 仅为兼容既有调用签名保留，不再参与任何降级判断。
    """
    del env  # 单一核心，无环境降级分支
    return Node6V5Policy(
        requested_core=POLICY_VERSION_V5_DEFENSIVE,
        effective_core=POLICY_VERSION_V5_DEFENSIVE,
    )


__all__ = [
    "POLICY_VERSION_V5_DEFENSIVE",
    "Node6V5Policy",
    "load_node6_v5_policy",
]
