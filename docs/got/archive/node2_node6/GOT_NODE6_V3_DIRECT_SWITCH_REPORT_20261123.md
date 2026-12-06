# GOT Node 6 v3 直接切换执行报告（2026-11-23）

> 上游：`GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md`。
> 预注册：`GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md`
> （`protocol_sha256=b22f4abec21c1c48c75fed311f5eb5c7bfa23a9c63d395f80ca9b528e9a37246`）。
> 阈值：`GOT_NODE6_V3_DIRECT_SWITCH_THRESHOLDS_20261123.json`
> （`thresholds_sha256=659016b4405d8e27af42f14195b4266d5dbe9ccffb204058db3f90589a5afab3`）。
> 代码锚点：`5b2775d`（`feat(got): Node6 v3 直接切换协议与回测阶段`）。
> 判定产物：`data/_replay/node6_v3_direct_switch.json`。

## 结论

**`hold`：不切换，`GOT_NODE6_CORE` 保持 v2 缺省。**

失败主因不是“v3 输给 v2”（v2 未作基准），而是：

1. R 评分在 K30 孔径上仍无排序信息：32 个可评价日 `tie_rate=98.12%`，选中集超额 h5 −0.14pp（未缩放）/ 现金缩放后 −0.04pp，CI 跨 0；N 网格无 N 通过冻结规则。
2. A6（G 臂）36 日回放完成，低覆盖日按预注册剔除后按臂读数判定；结果见 §4.2。
3. 归属 20 日闸门未启动条件：现有 pilot 仅 5 日、覆盖 58.0% <60%，R+AI `not_evaluated`，不扩 42 日。

## 1. 契约修复（WS-A）

| ID | 修复 | 验证 |
|---|---|---|
| A1 | `VETO_PACKS`（`no_veto` / `risk_only` / `full`）+ `Node6V3Policy.veto_pack`；`pending`+空 `veto_set` 启动报错；`resolve_veto_set()` 单一解析 | `test_pending_veto_pack_fails_fast`、`test_policy_v3_request_requires_frozen_veto_pack` |
| A2 | `board_events` 只用 `Match.admitted`；新增 `board_ai_evidence`（AI 归属优先、日历兜底）；情绪项归一化精确/家族；`coverage_floor` 按日按项置 0.5；`min_match_confidence` 接线；`strength_in_scoring` 报错 | `test_board_events_reject_substring_only_match`、`test_ai_evidence_takes_priority_over_calendar`、`test_sentiment_requires_normalized_exact_not_substring`、`test_coverage_floor_disables_term_without_bias` |
| A3 | `role_for_lane()` 单一映射：holdings→holding / ambush / cooling / mainline，其余（launch/exhausted/defensive/neutral/None）→watch；aggregator 与 output 共用 | `test_role_for_lane_covers_all_lanes` |
| A4 | `position_limit=None`/NaN → fallback；显式 `0`/负数 → 0 | `test_v3_position_missing_and_transition_fallback`、`test_engine_keeps_explicit_zero_position` |
| A5 | `score_evidence` 单一实现；`build_evidence_package` 直接调用 | `test_score_single_source_matches_score_evidence` |
| A6 | v3 跳过 `_deterministic_catalyst_promotion`；`ambush_pool_mode=exit_only` | `test_engine_end_to_end_v3_metadata_and_holdings` + v2 golden |
| A7 | screener v3 资格只认 `actionable_names`；Phase 2 消费 `confirmed_sectors`；`sector_score` 仍为 `strength_score` | `test_node6_feature_consumption` / `test_phase2_feature_consumption` / `test_screener_v2_contract` 共 27 passed |
| A8 | `node6_v3_meta` 增 `policy_snapshot / veto_pack / coverage_by_term / tie_rate / aperture_codes` | 引擎测试 + `unified.json` 落盘字段 |

v2 决策投影：`test_v2_decision_projection_frozen` 未改，回归通过。

## 2. 数据与口径

- 价格层：`board_ohlcv_cache` 358 板 × 581 日（2024-06-18 → 2026-11-09）。
- 证据层：36 个 `agent_glue.json + unified.json` 日；有前向收益的 h5 32 日、h10 28 日。
  2026-11-10/16/18 无缓存价格，A6 覆盖可测但不进入收益判定。
- 基准 B0：孔径前 30 等权；组合级同 `pos_t` 现金缩放。
- 主 horizon h5；h10 仅稳健性；成本 0/0.1%/0.2% 往返；block bootstrap 2000、seed=42、block_len=h。
- 否决主包 `risk_only`；`no_veto`/`full` 敏感性；per-gate 只描述。

## 3. A6 孔径现场回放（WS-C1）

`scripts/replay_node6_v3_a6.py --days 36`：真实 LLM、`K=30 ∪ 持仓` 孔径、只写
`data/got_daily/YYYYMMDD/_replay/node6_v3_a6/` 与 `data/_replay/node6_v3_a6/`，不写生产归档/DB。

- 36/36 日回放落盘；35 日 `status=ok`、1 日（2026-11-18）`S1_empty`（LLM 余额耗尽），
  按预注册不计入 G。35 个 ok 日均为 `coverage=1.0`。
- 有前向收益的 h5 31 日、h10 27 日；`effective_days` 6.2 / 4.4（h10 仅稳健性）。
- G（A6 strength）h5：均值 **−0.16pp**，CI95 [−0.63pp, +0.33pp]，逐票/日胜率 **48.4%**；
  h10 均值 −0.43pp，CI95 [−1.28pp, +0.50pp]。
- R（日历）h5：+0.05pp [−0.46pp, +0.59pp]；G−R h5 −0.21pp [−0.86pp, +0.48pp]。
  **A6 现场强度没有超过日历证据。**
- 结论：G `status=ok`（无覆盖/功效剔除），但未通过胜率、h5 CI 下界、h10 均值三项硬门槛。

## 4. 否决集在 K30 上重跑（WS-B1）

`risk_only − no_veto`（选择差，h5）：**−0.25pp，CI95 [−0.93pp, +0.39pp]，`null`**。
`risk_only` 与 `full` 的绝对选中集均值均为负且 CI 上界 <0（保护性，不是收益来源）。
per-gate 7 项全部 `insufficient_power`：G1 1 日、无效数据 0 日、过热 14 日、拥挤 21 日、
防买顶 10 日、硬拒绝 4 日、贴高 11 日（h5）。逐项只描述，不据此退役。

## 5. 归属与 R+AI（WS-C2）

`node4_attribution_price_prefilter` 现有 5 日：覆盖 29/50 = **58.0%**（<60%）、
`invalid=0`、`day_void=0`、88 calls。预注册要求 20 日闸门 + 50 对精度抽样；
精度抽样未执行（不伪造）。结论：**R+AI `not_evaluated`，不扩 42 日**。

## 6. 组合级现金/仓位（WS-B4）与 N（WS-B5）

R 模式（`risk_only`，32 日）：

| 指标 | h5 | h10 |
|---|---:|---:|
| 组合绝对（均值） | −0.53% CI [−1.02%, −0.03%] | −1.75% CI [−2.48%, −1.20%] |
| 组合超额 vs B0（现金缩放） | −0.04pp CI [−0.34pp, +0.23pp] `null` | −0.26pp CI [−0.55pp, +0.07pp] |
| 最大回撤 gap vs B0 | +0.83pp（通过 ≤2pp） | −3.74pp（劣于 B0，h10 不判） |
| 成本 0.1% 后点估计 | −0.57% | −1.79% |
| tie rate（恰 0.5） | 98.12% | — |
| 覆盖（按项均值） | 15.83% | — |

G 模式（主臂，31 日）：

| 指标 | h5 | h10 |
|---|---:|---:|
| 组合绝对（均值） | −0.64% CI [−1.22%, −0.04%] | −1.82% CI [−2.66%, −1.16%] |
| 组合超额 vs B0（现金缩放） | −0.17pp CI [−0.53pp, +0.11pp] | −0.38pp CI [−0.60pp, −0.16pp] |
| 最大回撤 gap vs B0 | −1.37pp（通过 ≤2pp） | −3.53pp |
| 成本 0.1% 后点估计 | −0.67% | −1.86% |
| tie rate | 10.65% | — |

N 网格：R 的 h5 CI95 下界全部 <0；G 的 N∈{3,5} CI 上界 <0，N≥8 跨 0，
N=20 胜率 58.1% 但 CI 下界 −0.27pp、N=30 均值 +0.09pp 但胜率 51.6% 且边际为 0。
**两臂均无 N 进入冻结链**（`frozen_n=null`）。价格层旧读数（§1.2）同向，但本判定只用证据层。

## 7. 判定

判定 JSON：`data/_replay/node6_v3_direct_switch.json` → **`decision=hold`**，
`arm=G`、`n=10`（N 冻结链为空，`no_n_passes`）。

| 检查 | 读数 | 阈值 | 结果 |
|---|---:|---|---|
| n_days_h5 / effective_days | 31 / 6.2 | ≥10 / ≥6 | ✅ |
| 逐票胜率 h5 | 48.39% | ≥55% | ❌ |
| 日组合胜率 h5 | 48.39% | ≥55% | ❌ |
| 选中集超额 h5 CI 下界 | −0.63pp | >0 | ❌ |
| 选中集超额 h10 均值 | −0.43pp | ≥0 | ❌ |
| 时间块一致性 | 2/3 块 >0；最差 −0.80pp | ≥2；≥−1.0pp | ✅ |
| 组合级超额 h5（主 N） | −0.17pp | >0 | ❌ |
| 组合级 h5 CI 下界 | −0.53pp | >0 | ❌ |
| 组合最大回撤 gap | −1.37pp | ≤+2pp | ✅ |
| 成本 0.1% 后点估计 | −0.67% | >0 | ❌ |
| tie rate（G） | 10.65% | <50% | ✅ |
| N 相邻/边际 | 链空 | 全过 | ❌ |

未通过项即失败指标，不得用“回测未过→上影子”解释。`GOT_NODE6_CORE` 保持 v2；
`veto_pack` 缺省仍 `pending`（v3 请求未冻结即报错），v2 路径零行为变化。

## 8. 失败归因与下一轮（预注册范围内）

1. **R 评分无信息**：`tie_rate=98.12%`，三项证据在 K30 上的日均覆盖仅
   capital 15.8%、catalyst/sentiment 接近 0；`coverage_floor=0.60` 按预注册把三项置为 0.5，
   评分退化为短名单顺序。不是阈值问题，是供数/聚合问题。
2. **G 臂**：A6 strength 覆盖 100%（35 个 ok 日），但 h5 均值 −0.16pp、CI 跨 0、
   胜率 48.4%，且 G−R −0.21pp；组合级同样为负。结论不是“覆盖不足”，而是
   **A6 强度排序在该孔径上没有可测 alpha**；加大 A6 调用/提高覆盖率不会救。
3. **归属**：5 日 pilot 覆盖 58%，不够 20 日闸门；R+AI 未评价，不构成失败证据。
4. **下一轮只允许改一项**：评分聚合（例如 rank 复合）另立预注册，
   或 Node 2 召回（K30 上限）另立 WI；**不得**回调阈值/N/臂，**不得**新增影子，
   **不得**回到 v1/v2 配对。

## 9. 产物

| 产物 | 路径 |
|---|---|
| 否决 K30 | `data/_replay/node6_v3_veto_aperture.json` |
| A6 回放 | `data/_replay/node6_v3_a6/`（36 日） |
| A6 读数 | `data/_replay/node6_v3_a6_live.json` |
| 归属读数 | `data/_replay/node6_v3_attr.json` |
| 组合 R | `data/_replay/node6_v3_portfolio.json` |
| 组合 G | `data/_replay/node6_v3_portfolio_g.json` |
| 判定 | `data/_replay/node6_v3_direct_switch.json` |

测试：`test_node6_v3_core` 18 / `test_node6_v3_phase0` 11 / `test_node6_v3_backtest` 6 /
`test_node6_v3_direct_switch` 10 / `test_news_attribution` 16 全通过；
集成 27 + Node 2 golden 91 通过。
