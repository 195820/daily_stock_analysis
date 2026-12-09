# -*- coding: utf-8 -*-
"""Node 6 v5-defensive 角色映射（`SectorIntel.sector_role`）。"""

from __future__ import annotations

from typing import Optional

__all__ = ["role_for_lane"]


def role_for_lane(lane: Optional[str], source: str) -> str:
    """单一角色映射：holdings/ambush/cooling/mainline，其余→watch。

    仅描述用途；`watch` 行不参与新买。
    """
    if source == "holdings":
        return "holding"
    if lane == "ambush":
        return "ambush"
    if lane == "cooling":
        return "cooling"
    if lane == "mainline":
        return "mainline"
    return "watch"
