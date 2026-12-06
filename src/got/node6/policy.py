# -*- coding: utf-8 -*-
"""Node 6 v3 policy 骨架（Phase 0）。

契约来源：`docs/got/archive/node2_node6/GOT_NODE6_V3_PLAN_20261118.md` §2.1 / §3 第 3 条。

设计约束：
- **默认仍走 v2**：`GOT_NODE6_CORE` 缺省 `v2`，Phase 0 只落观测；Phase 2 起
  `GOT_NODE6_CORE=v3` 才启用新选择核心。
- **三参数不预设**：`veto_set` / `scoring_mode` / `select_n` 由预注册回测冻结
  （§6.2），此处保留“未定”语义——回测结果落 `policy_snapshot()` 归档前不得写死。
- 字段名与计划 §2.1/§2.2 一一对应，避免 Phase 2 再改契约。

版本纪律：
- `POLICY_VERSION_V2` 是当前生产行为；`POLICY_VERSION_V3` 是 v3 核心生效后的版本号。
- `V3_IMPLEMENTED=False` 期间即使 `GOT_NODE6_CORE=v3`，`resolve_policy_version()`
  也只返回 v2（并告警），防止 Phase 0 被误当成已切换。
"""

from __future__ import annotations

import logging
import os
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

NODE6_CORE_ENV = "GOT_NODE6_CORE"
POLICY_VERSION_V2 = "v2"
POLICY_VERSION_V3 = "v3"
VALID_CORES = (POLICY_VERSION_V2, POLICY_VERSION_V3)

# Phase 2 已实现（2026-11-18）；仍默认 v2，`GOT_NODE6_CORE=v3` 才生效。
V3_IMPLEMENTED = True

# 预注册回测（§6.2）冻结的参数；未冻结前保持“未定”。
BACKTEST_PENDING_FIELDS = ("veto_pack", "veto_set", "scoring_mode", "select_n")

# §6.2（1）硬否决候选清单（回测判定用；不是生效配置）。
# 名称与实现位置一一对应，回测脚本与报告按此键引用，避免口径漂移。
VETO_CANDIDATES: tuple[str, ...] = (
    "g1_negative_catalyst",       # _check_negative_catalyst：★★★ + negative
    "invalid_data_or_suspended",  # candidate_universe 数据有效性（Node 2 已过滤，回归核对）
    "overheat_admission",         # _classify_all_sectors：overheat > OVERHEAT_ADMISSION_LIMIT
    "crowded_blacklist",          # _check_crowded_blacklist
    "anti_top_buy",               # _check_anti_top_buy（注意力闸 + 已发酵）
    "hard_exclude",               # _is_hard_exclude 全函数
    "entry_at_high",              # get_mainline_entry_max_dist 贴高入口约束
)

# 显式否决包（A1）：不得用空 `veto_set` 冒充“保留”。
# `pending` = 未冻结（v3 启动报错）；`no_veto` 只允许回测/显式实验使用。
VETO_PACKS: dict[str, tuple[str, ...]] = {
    "no_veto": (),
    "risk_only": (
        "g1_negative_catalyst",
        "invalid_data_or_suspended",
        "overheat_admission",
        "anti_top_buy",
        "entry_at_high",
    ),
    "full": VETO_CANDIDATES,
}
VETO_PACK_PENDING = "pending"


@dataclass(frozen=True)
class Node6V3Policy:
    """v3 机制参数。默认值 = 计划文本，除三参数外均可在 Phase 2 前调整。"""

    # ── 版本 ──
    policy_version: str = POLICY_VERSION_V3
    requested_core: str = POLICY_VERSION_V2
    effective_core: str = POLICY_VERSION_V2

    # ── 孔径（§2.1）──
    shortlist_k: int = 30
    max_candidates_mode: str = "k_plus_holdings"  # 硬上限 = K + 持仓数
    holdings_hold_only: bool = True               # 持仓只做 hold/reduce 标注，不参与新买

    # ── 评分（§2.1，R/G/H 互斥）──
    scoring_mode: str = "R"                       # R / G / H（回测冻结）
    evidence_missing_value: float = 0.5           # 缺失 = 中性、固定分母
    evidence_min_match_confidence: float = 0.75   # 身份匹配准入（§2.3）
    evidence_coverage_floor: float = 0.60         # 覆盖率门槛，低于则该项中性
    strength_in_scoring: bool = False             # strength 不进评分

    # ── 否决 / 选择（§6.2，回测冻结）──
    veto_pack: str = VETO_PACK_PENDING               # pending / no_veto / risk_only / full
    veto_set: tuple[str, ...] = ()                # 仅在显式自定时使用；pending + 空 = 报错
    select_n: Optional[int] = None                # None = 回测未冻结
    family_cap: int = 2                           # 每家族 ≤2（可配置）

    # ── 仓位（§2.1 v3 公式，Phase 2 接线）──
    position_formula: str = "v3"
    position_cap: float = 0.8                     # 上限沿用旧行为
    transition_penalty: float = 0.8
    transition_penalty_min_count: int = 5
    position_missing_fallback: float = 0.5        # Node 1 position_limit 缺失时降级

    # ── Node 4 AI 归属（§2.2 / Phase 1）──
    attribution_mode: str = "clusters"            # 聚簇 → 粗归属 → 合并 → 细审
    attribution_cluster_cap: int = 6              # 单簇归属板块上限
    attribution_review_batch_boards: int = 10     # 细审每批板块数
    attribution_max_llm_calls: int = 13           # 日预算，超预算降级不重试
    attribution_temperature: float = 0.0

    extra: dict = field(default_factory=dict)     # 预留扩展，避免 Phase 2 改类

    def snapshot(self) -> dict:
        """归档快照（tuple → list，可直接 json.dump）。"""
        data = asdict(self)
        data["veto_set"] = list(self.veto_set)
        return data

    def pending_backtest_fields(self) -> dict:
        """回测尚未冻结的字段与当前占位值（供报告/监控显式暴露）。"""
        return {name: getattr(self, name) for name in BACKTEST_PENDING_FIELDS}


def resolve_veto_set(policy: Any = None) -> tuple[str, ...]:
    """把 `veto_pack` 解析为实际生效的否决键集合（A1）。

    - `pending` + 显式 `veto_set` → 用显式集合（回测可自定）；
    - `pending` + 空 → 抛错，禁止“空集静默 no-veto”冒充保留；
    - `no_veto` / `risk_only` / `full` → 对应包；
    - 未知包名 → 抛错。
    """
    if policy is None:
        policy = Node6V3Policy()
    pack = str(getattr(policy, "veto_pack", VETO_PACK_PENDING) or VETO_PACK_PENDING).strip().lower()
    explicit = tuple(getattr(policy, "veto_set", ()) or ())
    if pack == VETO_PACK_PENDING:
        if explicit:
            return explicit
        raise ValueError(
            "[Node 6][policy] veto_pack=pending 且 veto_set 为空："
            "v3 否决集未冻结，拒绝启动（回测请显式 veto_pack=no_veto 或自定义 veto_set）"
        )
    if pack not in VETO_PACKS:
        raise ValueError(
            f"[Node 6][policy] 未知 veto_pack={pack!r}；合法值 {sorted(VETO_PACKS)} 或 {VETO_PACK_PENDING}"
        )
    return tuple(VETO_PACKS[pack])


def _read_core_env(env: Optional[Mapping[str, str]] = None) -> str:
    raw = (env if env is not None else os.environ).get(NODE6_CORE_ENV, POLICY_VERSION_V2)
    value = str(raw or "").strip().lower()
    if value not in VALID_CORES:
        logger.warning(
            "[Node 6][policy] %s=%r 非法（合法值 %s），按 v2 处理",
            NODE6_CORE_ENV, raw, "/".join(VALID_CORES),
        )
        return POLICY_VERSION_V2
    return value


def load_node6_policy(env: Optional[Mapping[str, str]] = None) -> Node6V3Policy:
    """读取 v3 policy；`requested_core` 与 `effective_core` 分离。

    Phase 0：`V3_IMPLEMENTED=False`，effective 恒为 v2，即使请求 v3 也告警降级。
    Phase 2 翻 `V3_IMPLEMENTED=True` 后 effective 才等于 requested。
    """
    requested = _read_core_env(env)
    effective = requested
    if requested == POLICY_VERSION_V3 and not V3_IMPLEMENTED:
        logger.warning(
            "[Node 6][policy] 收到 %s=v3，但 v3 核心尚未实现（Phase 0），本次按 v2 执行",
            NODE6_CORE_ENV,
        )
        effective = POLICY_VERSION_V2
    policy = Node6V3Policy(requested_core=requested, effective_core=effective)
    if effective == POLICY_VERSION_V3:
        # A1：v3 启动必须显式否决集；pending+空 在此 fail-fast。
        resolve_veto_set(policy)
    return policy


def resolve_policy_version(env: Optional[Mapping[str, str]] = None) -> str:
    """当前实际生效的 policy 版本（Phase 0 恒 v2）。"""
    return load_node6_policy(env).effective_core
