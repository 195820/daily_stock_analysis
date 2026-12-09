# -*- coding: utf-8 -*-
"""Node 6 板块名/资金流纯查表工具（从 `nodes/aggregator.py` 迁出）。

只承载无状态匹配逻辑：板块名归一化、别名变体、受控子串、泛化词根护栏，
以及资金流映射表的两阶段查找（原名匹配 + 别名表代理板严格匹配）。
调用方（Node 6 薄壳）通过本模块复用，避免在聚合节点里复制规则。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

from src.got import board_aliases

logger = logging.getLogger(__name__)

# 泛化后缀：匹配时需剥离，防止 "概念" 等无意义后缀造成假阳性
GENERIC_SUFFIXES = ("概念",)

# 高频泛化词根（≤3 字），子串匹配命中时标记为 generic（不可靠匹配）
GENERIC_ROOTS = frozenset({
    "AI", "芯片", "电力", "新能源", "医药", "军工", "消费", "金融",
    "周期", "地产", "汽车", "数据", "软件", "硬件", "网络", "通信",
    "光伏", "储能", "机器人", "智能", "科技", "信息", "生物",
})

# 资金流别名表缓存：按路径缓存（进程内只加载一次；文件缺失 → 空表）
_ALIAS_CACHE: dict[str, dict[str, list[str]]] = {}


def strip_generic_suffix(name: str) -> str:
    """剥离泛化后缀（'AIGC概念' → 'AIGC'），防止后缀成为假阳性匹配词素"""
    for suffix in GENERIC_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    return name


def split_sector_name(name: str) -> list[str]:
    """拆分板块名为子词列表。

    先剥离泛化后缀（"概念"等），防止拆出"概念"这种万能匹配词素。
    """
    # 先剥离泛化后缀，再拆分
    stripped = strip_generic_suffix(name)
    parts = [stripped]
    clean = re.sub(r'[（(].*?[）)]', '', stripped).strip()
    if clean != stripped:
        parts.append(clean)
    if len(clean) >= 4:
        for i in range(2, len(clean)):
            parts.append(clean[:i])
            parts.append(clean[i:])
    for sep in ['/', '、', '与', '及']:
        if sep in stripped:
            parts.extend(stripped.split(sep))
    # 过滤掉泛化后缀本身和过短词
    return [p for p in parts if len(p) >= 2 and p not in GENERIC_SUFFIXES]


def match_sector(
    name: str,
    target: str,
    min_substr_len: int = 3,
) -> tuple[bool, str]:
    """统一板块名匹配入口（A5）。

    匹配链路：归一化精确 → 别名变体 → 受控子串（≥min_substr_len 字）。

    Args:
        min_substr_len: L3 子串匹配的最小字数门槛，默认 3。

    Returns:
        (matched, match_type): match_type = "exact" / "alias" / "substring"
            / "narrow" / "generic" / "none"
        "generic" 表示命中泛化词根（护栏），调用方自行判断是否降权
        "narrow" 表示目标比查询更窄（查询是目标的子串）
    """
    if not name or not target:
        return False, "none"

    # L1: 归一化精确
    norm_name = board_aliases.normalize_sector_name(name)
    norm_target = board_aliases.normalize_sector_name(target)
    if norm_name == norm_target:
        return True, "exact"

    # L2: 别名变体交叉
    name_variants = board_aliases.sector_name_variants(name)
    target_variants = board_aliases.sector_name_variants(target)
    for nv in name_variants:
        for tv in target_variants:
            if nv == tv:
                return True, "alias"
            if board_aliases.normalize_sector_name(nv) == board_aliases.normalize_sector_name(tv):
                return True, "alias"

    # L3: 受控子串（≥min_substr_len 字，剥离后缀后）
    s = strip_generic_suffix(norm_name)
    t = strip_generic_suffix(norm_target)
    if len(s) >= min_substr_len and len(t) >= min_substr_len:
        if s in t or t in s:
            core = s if s in t else t
            if core in GENERIC_ROOTS:
                return True, "generic"
            if s in t and len(t) > len(s):
                return True, "narrow"
            return True, "substring"

    return False, "none"


def load_capital_flow_aliases(
    path: str | Path = "data/capital_flow_aliases.json",
) -> dict[str, list[str]]:
    """加载资金流查找别名表（缺省 data/capital_flow_aliases.json）。

    用途：Node 2 候选用 THS/问财命名（如"船舶"），东财 sector_flow_all 无同名板，
    通过别名映射到代理板（如"中船系"）补齐资金面覆盖。
    按路径做进程内缓存；文件缺失或解析失败 → 空表，不影响原逻辑。
    """
    cache_key = str(path)
    cached = _ALIAS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    aliases: dict[str, list[str]] = {}
    try:
        p = Path(path)
        if p.exists():
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            for k, v in (data.get("aliases") or {}).items():
                if isinstance(v, dict):
                    targets = v.get("targets") or []
                elif isinstance(v, list):
                    targets = v
                else:
                    targets = [v] if v else []
                aliases[k] = [str(t) for t in targets if t]
    except Exception as e:
        logger.warning(f"[Node 6] 加载资金流别名表失败: {e}")
    _ALIAS_CACHE[cache_key] = aliases
    return aliases


def lookup_flow_map(
    sector_name: str,
    flow_map: dict,
) -> tuple[Optional[float], Optional[str]]:
    """在资金流映射表中查找板块值。

    两阶段：
    1. 原名用 match_sector（归一化精确 → 别名 → 受控子串 ≥3 字，
       排除 generic/narrow 不可靠匹配）——避免 _fuzzy_match 的 2 字拆词
       子串命中导致"医药"→"医药电商"/"装修装饰"→"建筑装饰"错配。
    2. 未命中 → 别名表代理板【严格匹配】（去泛化后缀后相等）
    """
    # 阶段 1: match_sector（精确 → 别名 → 受控子串，排除 generic/narrow）
    for name, amount in flow_map.items():
        if not isinstance(name, str) or not name:
            continue
        matched, match_type = match_sector(sector_name, name, min_substr_len=3)
        if matched and match_type not in ("generic", "narrow"):
            try:
                return float(amount), name
            except (TypeError, ValueError):
                continue
    # 阶段 2: 资金别名表严格匹配（去泛化后缀后相等）
    for alias in load_capital_flow_aliases().get(sector_name, []):
        for name, amount in flow_map.items():
            if not isinstance(name, str) or not name:
                continue
            if strip_generic_suffix(name) == strip_generic_suffix(alias):
                try:
                    return float(amount), name
                except (TypeError, ValueError):
                    continue
    return None, None
