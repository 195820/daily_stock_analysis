# -*- coding: utf-8 -*-
"""Node 6 v3 选择核心（`docs/got/archive/node2_node6/GOT_NODE6_V3_PLAN_20261118.md`）。

Phase 0 只落 policy 骨架与观测字段；`GOT_NODE6_CORE` 缺省仍走 v2，
选择/评分/仓位行为零改动。Phase 2 在此包内实现 aperture/identity/evidence/
risk/score/select/output。
"""

from src.got.node6.policy import (  # noqa: F401
    NODE6_CORE_ENV,
    POLICY_VERSION_V2,
    POLICY_VERSION_V3,
    VETO_PACKS,
    Node6V3Policy,
    load_node6_policy,
    resolve_policy_version,
    resolve_veto_set,
)
