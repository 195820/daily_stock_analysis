# -*- coding: utf-8 -*-
"""Node 6 唯一核心：v5-defensive（`got_node_6_v2_0.md` §三）。

`src/got/node6/v5_defensive.py` + `semantic_verify.py` + `regime.py` 是 Node 6
的唯一实现；v2/v3 选择核心已退役。
"""

from src.got.node6.policy import (  # noqa: F401
    POLICY_VERSION_V5_DEFENSIVE,
    Node6V5Policy,
    load_node6_v5_policy,
)

__all__ = [
    "POLICY_VERSION_V5_DEFENSIVE",
    "Node6V5Policy",
    "load_node6_v5_policy",
]
