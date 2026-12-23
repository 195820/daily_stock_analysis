# GOT 文档导航

> 更新：2026-12-23。旧版失效架构与历史过程稿已清理，只在 [`archive/README.md`](archive/README.md) 保留基础索引；当前文档只描述现行代码与有效计划。

## 现行文档

| 文档 | 用途 |
| --- | --- |
| [`architecture.md`](architecture.md) | GOT Node 1–7、数据供给、归档与当前开关的权威描述 |
| [`backlog.md`](backlog.md) | 当前未完成事项（仅保留现行条目） |
| [`verification.md`](verification.md) | 当前待验证/影子期清单与 2026-12-10 基线 |
| [`RESEARCH_REDLINES_AND_ASSETS.md`](RESEARCH_REDLINES_AND_ASSETS.md) | 已证伪方向、研究红线与保留的数据资产 |
| [`archive/README.md`](archive/README.md) | 归档索引（仅索引，不存放历史正文） |
| [`../AGENTS.md`](../AGENTS.md) | 开发、文档治理、影子四问与运行规范真源 |

## 现行实施计划（`plans/`）

| 计划 | 状态 |
| --- | --- |
| [`plans/GOT_NODE2_V2_UNBLOCKED_20261207.md`](plans/GOT_NODE2_V2_UNBLOCKED_20261207.md) | Node 2 Ind-1+Con-A2 定稿与本地接入记录 |
| [`plans/GOT_NODE2_NODE6_V5_DEFENSIVE_20261206.md`](plans/GOT_NODE2_NODE6_V5_DEFENSIVE_20261206.md) | Node 2 全量供数 + Node 6 防御/唤醒中枢（v5-defensive） |
| [`plans/GOT_NODE3_V2_0_20261208.md`](plans/GOT_NODE3_V2_0_20261208.md) | Node 3 v2.0 资金流动与博弈观测引擎 |
| [`plans/GOT_NODE4_V2_0_20261208.md`](plans/GOT_NODE4_V2_0_20261208.md) | Node 4 v2.0 事实催化与潜伏事件引擎 |
| [`plans/GOT_NODE4_V3_0_20261222.md`](plans/GOT_NODE4_V3_0_20261222.md) | Node 4 v3.0 三轨 + 一锚事件驱动情报引擎（已实施，默认关闭） |
| [`plans/GOT_NODE6_V2_0_20261208.md`](plans/GOT_NODE6_V2_0_20261208.md) | Node 6 v2.0（`v5_defensive` 唯一核心） |
| [`plans/GOT_PHASE1_SMOKE_30_20261209.md`](plans/GOT_PHASE1_SMOKE_30_20261209.md) | Phase 1 smoke 缺陷联合修复与 30 日账本回填 |
| [`plans/GOT_PHASE2_NODE7_V2_0_20261209.md`](plans/GOT_PHASE2_NODE7_V2_0_20261209.md) | Phase 2 Node 7 v2.0 精简执行壳 |
| [`plans/GOT_D2_30M_CROWDED_DIVERGENCE_20261210.md`](plans/GOT_D2_30M_CROWDED_DIVERGENCE_20261210.md) | D2 30m 增量管道与 `crowded_divergence` 后移 |
| [`plans/node6_v2_local_runner.md`](plans/node6_v2_local_runner.md) | 本地每日 GOT runner |
| [`plans/GOT_RUN_REVIEW_20261217.md`](plans/GOT_RUN_REVIEW_20261217.md) | 2026-12-17 运行复盘与 P0/P1/P2 改进实施基线 |
| [`plans/GOT_PREREG_STRATEGY_20261217.md`](plans/GOT_PREREG_STRATEGY_20261217.md) | 待批准：Node 7 策略与「核心 vs 延伸」正交归因预注册（冻结） |

## 影子治理

新增/保留任何 `*_SHADOW`、`MODE=shadow`、`REVIEW=shadow`：先过 [`../AGENTS.md`](../AGENTS.md)「影子模式治理」四问，并在 `src/got/shadow_registry.py` 登记；能回测/可回放的 gate 不得新开 shadow，到期默认退役。机器检查：`scripts/check_shadow_registry.py --fail-on-expired`。
