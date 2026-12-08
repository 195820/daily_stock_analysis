# -*- coding: utf-8 -*-
"""Node 4 v2.0：非严格 JSON 提取与截断修复。

行为与 ``NewsAnalysisNode._extract_json`` / ``_repair_truncated_json`` 逐字一致，
供四桶抽取复用；不改变现行 Node 4 解析口径。
"""

from __future__ import annotations

import json
import re
from typing import Dict, Optional


def extract_json(text: str) -> Optional[Dict]:
    """从 LLM 输出中提取 JSON（兼容 markdown 代码块与截断修复）。"""
    if not text:
        return None
    # 去除 markdown 代码块标记
    cleaned = re.sub(r"```(?:json)?\s*", "", text)
    cleaned = cleaned.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # 尝试提取第一个 { ... } 块
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
        # 处理截断 JSON：补齐未闭合的括号
        repaired = repair_truncated_json(cleaned)
        if repaired:
            return repaired
    return None


def repair_truncated_json(text: str) -> Optional[Dict]:
    """尝试修复被 max_tokens 截断的 JSON（补齐未闭合括号）。"""
    if not text or "{" not in text:
        return None

    # 从第一个 { 开始
    start = text.index("{")
    truncated = text[start:]

    # 移除尾部不完整的键值对（以逗号或不完整字符串结尾）
    truncated = re.sub(r',\s*"[^"]*"?$', "", truncated)
    truncated = re.sub(r',\s*\}$', "}", truncated)

    # 统计未闭合的括号，从后往前补
    stack = []
    in_string = False
    escape_next = False
    for ch in truncated:
        if escape_next:
            escape_next = False
            continue
        if ch == "\\":
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ("{", "["):
            stack.append(ch)
        elif ch == "}" and stack and stack[-1] == "{":
            stack.pop()
        elif ch == "]" and stack and stack[-1] == "[":
            stack.pop()

    # 如果在字符串中截断，先关闭字符串
    if in_string:
        truncated += '"'

    # 补齐括号
    for opener in reversed(stack):
        truncated += "}" if opener == "{" else "]"

    try:
        return json.loads(truncated)
    except json.JSONDecodeError:
        return None


__all__ = ["extract_json", "repair_truncated_json"]
