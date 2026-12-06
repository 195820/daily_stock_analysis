# GOT Node 2 因子聚簇与代表因子研究现状（2026-11-29）

- 日期：2026-11-29
- 状态：**node2_recall_gate_defined**（见 §18）
- 性质：offline exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 当前判定：`decay_wf_rejected`（见 §28）
- 生产影响：无

## 0. 一句话现状

47 旧因子 + 25 经典因子统一到 `Y_high=U5 top30` 后，全量重聚簇为 10 个代表、穷举 1023 个等权子集：
**0 个过闸，1023 个 OOS Δ 全部为负，BH q 全为 1.0，最佳子集仍低于 ma60。**
但当前实验的**聚类宇宙、代表选择、簇结构**均有明显设计问题，不能据此断言“经典因子无价值”。

## 1. Y/S/T：新唯一口径（2026-11-27 冻结）

来自 `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`：

| 层 | 定义 |
|---|---|
| **Y_high** | 每日 `U5 top30`；`U5=(T+5收益-000905)/(vol20×√5)`；K=30 |
| **宽口径研究标签** | 每日 `U5 top20%`（固定百分比，约 70 个/日；非正式 Y_high） |
| **实盘 gate** | `E[U5] > hurdle`（成本+要求超额+风险惩罚；绝对阈值，数量可变） |
| **S** | 收阳天数比例 ≥ 80% |
| **T** | `T_score ≥ 0.4` + 20 日均额 ≥ 1 亿 |
| **联合 gate** | `Y_high & S & T` |
| **quiet8** | **已退役**；仅诊断/对照，不是 Y |
| **raw ret5 top30** | **已退役**；仅诊断/对照，不是 Y |

> **旧 quiet8 不能保证每日 30 个**：561 日实测，`ret5≥8%` 日均 13.6（中位 2），
> `quiet5=1`（旧 quiet8）日均 4.0（中位 0）；分别有 506/561、542/561 天不足 30。
> 这是新 `Y_high` 改为 `U5 top30`（相对排名，30 由构造保证）的原因；旧条件只作 diagnostic/control。

这里的“冻结”不是“旧口径”，而是**预注册锁定**：

- Y_high 是当前**唯一正式 target**；
- S/T 是当前**唯一正式 gate**；
- quiet8、raw ret5 top30 只能作诊断/对照，不能参与决策；
- “冻结”表示结果出来前后都不允许临时改定义，避免事后换 Y。

基线复核：

```text
ma60 OOS precision@30 = 16.6834%
OOS days = 199
每日 y_set 大小 = 30
```

与旧 9 簇归档的 `16.683%` 一致，说明 U5-top30 标签路径未串位。

## 2. 三套实验的实测结果

### 2.1 旧 47 因子 / 9 簇 PC1

来源：

- `GOT_NODE2_9CLUSTER_ALL_SUBSETS_REPORT_20261128.md`
- `GOT_NODE2_9CLUSTER_ALL_SUBSETS_PREREGISTRATION_20261128.md`
- `GOT_NODE2_CLUSTER6_ALL_SUBSETS_REPORT_20261128.md`

| 项 | 值 |
|---|---:|
| 因子 | 47 个现有 GOT 因子 |
| 聚类 | V3 冻结 9 簇；每簇 PC1；原 6/7 合并 |
| 子集 | 511 个非空等权子集 |
| Target | `U5 top30` |
| 多重比较 | 511 个全 BH |
| OOS | 199 日 |
| 最佳子集 | `{6,9}` **16.650%** |
| ma60 OOS | **16.683%** |
| 过闸数 | **0** |
| BH q | 全 1.0 |
| 旧簇 6 PC1 2026 | **16.399%**（CLUSTER6 报告/JSON） |
| ma60 full | **13.796%**（旧 9cluster JSON 口径） |

注意：

- 旧 9 簇 **去重预注册**按训练段 IC vs **U5** 选代表；
- 旧 9 全子集脚本实际使用 **PC1 簇分数**，不是单代表；
- cluster 6 含 `c_ma60_bias`，最佳 `{6,9}` 接近 ma60，不构成独立增量；
- `ma60 full 13.796%` 与全样本面板 `c_ma60_bias full 13.477%` 是不同 top30 并列处理口径，不能混用。

### 2.2 新 25 经典因子 / 8 簇单代表

来源：

- `GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`
- `GOT_NODE2_TECH_CLUSTER_SUBSETS_REPORT_20261128.md`
- JSON：`data/_replay/node2_tech_cluster_subsets.json`

| 项 | 值 |
|---|---:|
| 因子 | 25 个经典技术因子 |
| 聚类 | 训练段 average-linkage；8 簇；每簇 1 代表 |
| 子集 | 255 个非空等权子集 |
| 主 Target | quiet8（**off-spec**） |
| 多重比较 | 初版只对 top20 做 BH |
| OOS | 199 日 |
| quiet8 最佳 | **19.69%** vs ma60 **21.65%** |
| quiet8 Δ | 255 个全负 |
| raw ret5 top30 最佳 | **15.695%** vs 同口径 ma60 **20.536%** |
| 过闸数 | **0** |

代表选择口径错误：

- 该脚本 `factor_ic` 使用 **raw ret5**；
- 与旧 9 去重预注册的 **IC vs U5** 不一致；
- 因此经典 8 簇与旧 9 簇不仅 target 不同，**代表选择标签也没有对齐**。

质量数字（均为上述 **raw ret5** 口径，不是 U5）：

- 25 因子训练 IC 范围约 **−0.0545 ～ +0.0494**；
- **10/25 为负 IC**；
- 8 个代表里 **3 个负 IC**：`vrsi14`、`realized_vol20`、`gap5`；
- `high52_prox` IC 最高 +0.0494，但 coverage **58.5%**；
- cluster 4 把 12 个振荡器压成 `donchian20`；
- **17/25 个因子没有被单独检验**。

**经典 25 在统一 72 之前没有独立的 Y_high 结果。**

### 2.3 统一 72 因子 / 10 簇单代表

来源：

- 预注册：`GOT_NODE2_UNIFIED72_CLUSTER_PREREGISTRATION_20261129.md`
- 报告：`GOT_NODE2_UNIFIED72_CLUSTER_REPORT_20261129.md`
- 脚本：`scripts/audit_node2_unified72_cluster.py`
- JSON：`data/_replay/node2_unified72_cluster.json`

| 项 | 值 |
|---|---:|
| 因子 | 47 现有 + 25 经典 = **72** |
| 聚类 | 训练段 average-linkage；K=10；每簇 1 代表 |
| 代表选择 | 训练段 rank IC vs **U5**；coverage 仅 tie-break |
| 子集 | **1023** 个非空等权子集 |
| Target | **Y_high = U5 top30** |
| 多重比较 | 1023 个全 BH |
| OOS | 199 日 |
| ma60 OOS | **16.683%** |
| 最佳子集 | `{b_launch_trigger, high52_prox}` |
| 最佳 OOS | **16.164%** |
| Δ vs ma60 | **−0.519pp** |
| CI95 | **[−3.74, +2.66]** |
| 过闸数 | **0** |
| 1023 个 Δ | **全负**；范围 −10.15pp ～ −0.519pp |
| BH q | **全 1.0** |

#### 10 个代表

| 簇 | 成员数 | 代表 | IC vs U5 | coverage |
|---:|---:|---|---:|---:|
| 1 | 2 | `c_reversal_5` | −0.0019 | 1.000 |
| 2 | 7 | `b_ambush_accumulation_score` | −0.0039 | 1.000 |
| 3 | 2 | `c_pv_corr_20` | −0.0157 | 1.000 |
| 4 | 1 | `b_launch_trigger` | −0.0169 | 1.000 |
| 5 | 5 | `breadth_price_divergence_20` | −0.0075 | 1.000 |
| 6 | 3 | `trend_r2_20` | **+0.0290** | 1.000 |
| 7 | **49** | `high52_prox` | **+0.0492** | **0.587** |
| 8 | 1 | `breadth_thrust_10` | −0.0052 | 1.000 |
| 9 | 1 | `b_ambush_probe_score` | **+0.0072** | 1.000 |
| 10 | 1 | `gap5` | −0.0176 | 1.000 |

代表来源：

- **7 个来自旧 47**；
- **3 个来自经典 25**：`trend_r2_20`、`high52_prox`、`gap5`；
- JSON 已写入 `summary.rep_source_breakdown`；
- JSON meta 已写入 `coverage_source="raw"`；
- 7/10 代表训练 IC 为负。

#### ma60 为什么没成为代表

`c_ma60_bias` 确实在 cluster 7 内，但代表按 IC vs U5 选：

```text
high52_prox  IC = +0.0492
c_ma60_bias  IC = +0.0052
```

`high52_prox` 胜出；coverage 只在 IC 并列时参与 tie-break。
ma60 不是被聚类丢弃，而是没有成为 49 成员簇的代表，仍作为独立基线保留。

#### 最佳子集与 ma60 的 top30 重合率

`{b_launch_trigger, high52_prox}`：

| 区间 | 平均重合率 | 平均重合数/30 |
|---|---:|---:|
| train 356 日 | 21.82% | 6.55 |
| **OOS 199 日** | **40.12%** | **12.04** |
| full 555 日 | 28.38% | 8.51 |

OOS 仍有约 **59.9%** 的 top30 不同，但 precision 反而低 0.519pp；
换掉的部分没有带来净增量。

## 3. 当前诊断

### 3.1 已修正的问题

| 问题 | 状态 |
|---|---|
| quiet8 被当作 Y | 已纠正；统一 72 使用 Y_high |
| 经典 8 簇代表选择用 raw ret5 | 已记录；统一 72 改为 IC vs U5 |
| 旧报告引用无出处 15.96% | 已删除；改用 16.399% / 16.650% |
| ma60 full 口径混用 | 已标注：13.796（旧9cluster） vs 13.477（面板） |
| 1023 只做 top20 BH | 已改为 1023 全族 BH |
| coverage 用 pct 导致全 1.0 | 已修正为 raw；`high52_prox=0.5874` |
| 代表来源未写入 JSON | 已写入 `summary.rep_source_breakdown` |

### 3.2 仍存在的设计问题

#### P0：因子宇宙未去重

47 与 25 存在大量概念重复：

```text
b_vol20           vs realized_vol20
d_adx14           vs dmi_spread14
c_ma60_bias       vs high52_prox / trend_r2_20
b_rrg_ratio_20    vs e_market_rs_20
```

直接 72 列聚类会把同一趋势/波动/振荡器维度反复计入，
放大主簇，导致后续代表性失真。

**优先修去重，而不是先调 K。**
去重后宇宙可能自然缩到约 30–40 个因子，49 成员大簇可能自然消解。

#### P0：49 成员大簇

- K=10 固定；average linkage 无簇大小约束；
- 72 个高相关因子里，趋势/动量/波动/振荡器高度共线；
- 结果 cluster 7 吞掉 **49/72（68%）**；
- 小簇不是“空”，而是独立但弱/负 IC 的因子；
- 该结构说明当前“10 个代表覆盖 72 因子”不成立。

49 大簇**更可能是“无去重的高相关因子宇宙”问题，K 未必是主因**。
在未去重前调 K，只是在错误宇宙上换切法。

#### P0：代表选择与评估指标不一致

- 代表按训练段 `IC vs U5` 选；
- 最终评估是 `top30 precision@30`；
- IC 高不等于 top30 命中高；
- `high52_prox` 是最典型例子：IC 最高，但 coverage 58.7%，OOS 单因子 15.913%，低于 ma60；
- 单代表丢掉 49 个成员的信息；
- 7/10 代表 IC 为负，仍被硬选为代表。

#### P1：S/T 未接入

- 当前只测 Y_high 排序；
- 冻结最终 gate 是 `Y_high & S & T`；
- S/T 只有约 104 日重叠窗口，不能直接套到 199 日；
- 因此当前结论不是最终可交易目标的表现。

#### P1：OOS 复用

- 2026 OOS 已被多轮研究看过；
- 1023 子集 + BH 仍是事后窗口；
- 0/1023 只能说明“本轮没有增量”，不是新鲜确认。

#### P2：K 敏感性不能在同一 OOS 上选

- 不能在同一 OOS 上跑 K=10/15/20 后挑最好结果；
- 若未来做 K 敏感性，只能作为**诊断报告**，不得据此挑 K、代表或子集；
- 主实验必须预注册**单一 K 规则**（例如 train-only 稳定性定 K），OOS 只跑一次。

## 4. 仍然成立的结论

1. **ma60 仍是强基准**：OOS 16.683%，199 日。
2. **旧 9 簇、经典 8 簇、统一 72 三套都没有过闸**：
   - 0/511；
   - 0/255；
   - 0/1023。
3. **统一 72 的 1023 个子集全部负 Δ，BH q 全 1.0**。
4. **当前没有证据表明 47/25 的等权代表组合能超过 ma60。**
5. **生产零改动**是正确状态。

## 5. 不能成立的结论

1. **“经典因子完全无价值”**：  
   17/25 未被单独检验；49 大簇压缩；代表规则有偏；不能下此结论。
2. **“统一 72 是一次公平的全量聚类”**：  
   未去重、K=10 固定、单代表、49 大簇，不能称为公平覆盖。
3. **“代表选择没有问题”**：  
   IC vs precision 错配；coverage 只 tie-break；负 IC 代表仍被使用。
4. **“K 是唯一主因”**：  
   更优先的问题是因子宇宙去重；去重前调 K 不解决共线。

## 6. 若继续研究：建议顺序

### 第一步：冻结 canonical 因子宇宙

> **方法已冻结（2026-11-29，v2）**：`GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md`
> （S1→S2→S0→S3–S6、τ=0.90、无 K、零目标、pairwise-complete、预热 lead、
> |ρ|+镜像注册表、极性核心、ARI 中止门）。
> 本文 §7 七问已在该文档 §5 冻结回答；状态 `method_frozen_not_run`，尚未执行。

- 明确 47 vs 25 的概念重复映射；
- 决定保留旧 47、保留经典 25，还是去重后的并集；
- 去重规则、保留理由、覆盖率门槛全部预注册；
- **不要在未去重前继续调 K。**

### 第二步：聚类设计

- 用 train-only 规则定 K（稳定性/轮廓/相关性阈值）；
- 预注册单一 K 规则，OOS 只跑一次；
- K 敏感性只作诊断，不参与选择；
- 簇大小约束/大簇 PC1/medoid 作为预注册选项；
- 不再用“固定 K=10 + 单代表”直接覆盖 72 因子。

### 第三步：代表选择

- 与评估指标对齐：优先训练段 `top30 precision`，不是只看 IC；
- 设置 coverage 门槛（如 ≥0.8）；
- 大簇用 PC1/medoid；
- 全负 IC 的簇允许“不选代表”，不要硬塞；
- 代表选择只用 train，OOS 不参与。

### 第四步：评估

- Target：Y_high；
- 全部非空子集；
- 全族 BH；
- S/T 单独做最终 gate；
- 新鲜 OOS 或 walk-forward；
- 不在同一 OOS 上调 K/代表/阈值后挑结果。

## 7. 当前未决问题

1. 47 旧因子与 25 经典因子如何映射/去重？保留哪套？
2. K 用 train-only 稳定性规则还是相关性阈值？预注册选哪一个？
3. 大簇用单代表、PC1 还是 medoid？
4. 覆盖率门槛设多少？`high52_prox=0.587` 是否直接排除？
5. 全负 IC 的簇是否允许空代表？
6. 是否继续做 S/T 最终 gate，还是先停止因子搜索？
7. 新鲜 OOS 从哪一段开始，如何避免复用 2026 全段？

> 上述 7 问已在 `GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md` §5 逐条冻结回答：
> 并集 89 / τ=0.90 无 K / 簇内等权均值（medoid 仅命名）/ coverage 0.80 / 结构层不看 IC /
> 不接 S/T / 确认窗口 = 2026-11-09 之后 ≥60 交易日。本文档保留为历史问题清单。

## 8. 产物清单

### 预注册 / 报告

- `docs/got/plans/GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md`（方法冻结，v3）
- `docs/got/plans/GOT_NODE2_CANONICAL_DEDUP_RUN1_20261129.md`（S0 中止记录）
- `docs/got/plans/GOT_NODE2_CANONICAL_DEDUP_REPORT_20261129.md`（v3 结果）
- `docs/got/plans/GOT_NODE2_CANONICAL_SUPERVISED_PREREGISTRATION_20261129.md`
- `docs/got/plans/GOT_NODE2_CANONICAL_SUPERVISED_REPORT_20261129.md`
- `docs/got/plans/GOT_NODE2_CANONICAL_SUPERVISED_REPORT_V2_20261129.md`
- `docs/got/plans/GOT_NODE2_CANONICAL_SCALE_FIX_ADDENDUM_20261129.md`
- `docs/got/plans/GOT_NODE2_CANONICAL_MODEL_SCREEN_PREREGISTRATION_20261129.md`
- `docs/got/plans/GOT_NODE2_CANONICAL_MODEL_SCREEN_REPORT_20261129.md`
- `docs/got/plans/GOT_NODE2_CANONICAL_RAW_UNIT_GBDT_ADDENDUM_20261129.md`
- `docs/got/plans/GOT_NODE2_CLASSIC_ALGOS_REPORT_20261129.md`
- `docs/got/plans/GOT_NODE2_RECALL_GATE_ADDENDUM_20261129.md`
- `docs/got/plans/GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`
- `docs/got/plans/GOT_NODE2_9CLUSTER_ALL_SUBSETS_PREREGISTRATION_20261128.md`
- `docs/got/plans/GOT_NODE2_9CLUSTER_ALL_SUBSETS_REPORT_20261128.md`
- `docs/got/plans/GOT_NODE2_CLUSTER6_ALL_SUBSETS_REPORT_20261128.md`
- `docs/got/plans/GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`
- `docs/got/plans/GOT_NODE2_TECH_CLUSTER_SUBSETS_REPORT_20261128.md`
- `docs/got/plans/GOT_NODE2_TECH_CLUSTER_YHIGH_REEVAL_PREREGISTRATION_20261128.md`（未执行）
- `docs/got/plans/GOT_NODE2_UNIFIED72_CLUSTER_PREREGISTRATION_20261129.md`
- `docs/got/plans/GOT_NODE2_UNIFIED72_CLUSTER_REPORT_20261129.md`
- `docs/got/plans/GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md`
- `docs/got/plans/GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md`
- `docs/got/plans/GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md`
- `docs/got/plans/GOT_NODE2_STRATEGY_FACTORS_BATCH2_REPORT_20261129.md`
- `docs/got/plans/GOT_NODE2_GAP_FILTER_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_GAP_FILTER_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_MISSING_MF_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_MISSING_MF_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_DEDUP_EVENT_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_DEDUP_EVENT_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_CAPACITY_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_CAPACITY_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_POSITIVE_EXPERT_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_POSITIVE_EXPERT_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_SHRINKAGE_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_SHRINKAGE_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_UTILITY_REGRESSION_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_UTILITY_REGRESSION_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_COMBINATION_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_COMBINATION_REPORT_20261130.md`
- `docs/got/plans/GOT_NODE2_DECAY_VALIDATION_PREREGISTRATION_20261130.md`
- `docs/got/plans/GOT_NODE2_DECAY_VALIDATION_REPORT_20261130.md`

### 脚本 / JSON

- `scripts/audit_node2_9cluster_all_subsets.py`
- `scripts/audit_node2_tech_cluster_subsets_npz.py`
- `scripts/audit_node2_unified72_cluster.py`
- `scripts/audit_node2_chan_structure_factors.py`
- `scripts/audit_node2_strategy_factors_batch2.py`
- `scripts/audit_node2_canonical_dedup.py`
- `scripts/audit_node2_canonical_supervised.py`
- `scripts/audit_node2_canonical_model_screen.py`
- `scripts/audit_node2_raw_unit_gbdt.py`
- `scripts/audit_node2_classic_algos.py`
- `scripts/audit_node2_recall_gate.py`
- `scripts/audit_node2_gap_filter.py`
- `scripts/audit_node2_missing_mf.py`
- `scripts/audit_node2_dedup_event.py`
- `scripts/audit_node2_capacity.py`
- `scripts/audit_node2_positive_expert.py`
- `scripts/audit_node2_shallow_grid.py`
- `scripts/audit_node2_utility_regression.py`
- `scripts/audit_node2_combination.py`
- `scripts/audit_node2_decay_validation.py`
- `scripts/audit_node2_tech_cluster_yhigh.py`（已写，未运行）
- `data/_replay/node2_9cluster_all_subsets.json`
- `data/_replay/node2_tech_cluster_subsets.json`
- `data/_replay/node2_unified72_cluster.json`
- `data/_replay/node2_chan_structure_factors.json`
- `data/_replay/node2_strategy_factors_batch2.json`
- `data/_replay/node2_canonical_dedup.json`
- `data/_replay/node2_canonical_supervised.json`
- `data/_replay/node2_canonical_model_screen_wide.json`
- `data/_replay/node2_canonical_gbdt_fixed.json`
- `data/_replay/node2_raw_unit_gbdt.json`
- `data/_replay/node2_classic_algos.json`
- `data/_replay/node2_recall_gate.json`
- `data/_replay/node2_gap_filter.json`
- `data/_replay/node2_missing_mf.json`
- `data/_replay/node2_dedup_event.json`
- `data/_replay/node2_capacity.json`
- `data/_replay/node2_positive_expert.json`
- `data/_replay/node2_shallow_grid.json`
- `data/_replay/node2_utility_regression.json`
- `data/_replay/node2_combination.json`
- `data/_replay/node2_decay_validation.json`

### 验证记录

```text
ma60 OOS 16.6834% / 199 日 / y_set=30        passed
统一 72: 1023 子集，0 过闸，q 全 1.0          passed
coverage_source=raw; high52_prox=0.5874       passed
py_compile scripts/audit_node2_unified72_cluster.py  passed
JSON jq meta/summary                          passed
```

## 9. 停止线

- 不再在同一 2026 OOS 上调 K、代表规则、覆盖率门槛或子集后挑结果。
- 不切生产、不进 shadow、不改 `_pre_rank_features`。
- 若继续，先按 §12 的冻结方法完成 canonical 因子宇宙去重（S0–S6），再写新预注册。

## 10. 追加：缠论结构因子（2026-11-29，用户要求先试新增因子）

用户裁决：在去重之前，先从项目内 skill（`strategies/chan_theory.yaml` / `wave_theory` /
`box_oscillation` / `one_yang_three_yin` / `shrink_pullback`）提取新因子试一轮。

- 预注册：`GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md`
- 报告：`GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md`
- 11 个结构因子（分型/笔/中枢/背驰/三买/斐波回撤/形态），冻结 `Y_high` 199 日 OOS：

| 家族 | 数量 | 过闸 | 最佳 |
|---|---:|---:|---|
| A 单因子 | 11 | **0** | `z_zs_pos` −1.07pp（CI [−4.24, +1.84]） |
| B 预注册组合 | 3 | **0** | `blend_ma_all` **+0.17pp**（CI [−1.22, +1.52]，q=1.0） |

- 新因子与现有 47 因子最大 |ρ| = **0.56**：结构信息确实是新的，但没有转化为 top30 命中。
- 结论：结构因子方向同样零增量；停止线不变，下一步回到 §6 第一步 **canonical 因子宇宙去重**。

## 11. 追加：策略 skill 因子批 2（2026-11-29）

用户指出 skill 不止缠论，要求继续提取。可计算的仅剩趋势/量能/相对强度类，
其余 skill 依赖个股/资金/舆情/财务，板块日线无法计算（明细见报告 §1）。

- 预注册：`GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md`
- 报告：`GOT_NODE2_STRATEGY_FACTORS_BATCH2_REPORT_20261129.md`
- 6 因子（金叉、均线发散、放量突破、平台收敛、底部放量、5 日相对强度）：

| 家族 | 数量 | 过闸 | 最佳 |
|---|---:|---:|---|
| C 单因子 | 6 | **0** | `v_rs_mom5` −1.31pp（CI [−5.01, +2.03]） |
| D 预注册组合 | 3 | **0** | `blend_ma_all` −1.39pp（CI [−3.95, +1.06]，q=0.996） |

关键诊断：

- `v_rs_mom5` 与 `c_reversal_5` 排名 **ρ=−1.000**（raw 与存储方向均如此；属有意反向构念），不是新因子；
- `v_breakout_quality` 训练段非零率 **2.2%**，实际是“全 0 + 0.5 填充”；
- 训练 IC 为正的 `v_ma_spread_mom5` / `v_platform_compression` OOS 分别 −3.48pp / −7.10pp。

两轮 skill 因子（缠论 11 + 策略 6）合计：**0/17 单因子、0/6 组合过闸**。
因子提取方向收口；下一步不变：**canonical 因子宇宙去重**。

## 12. 去重与聚簇：方法已冻结（2026-11-29）

用户裁定：去重/聚簇**先定方法**，不得重蹈“先跑再解释”的覆辙。

- 方法规格：`GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md`（**v3**）
- 状态：`stop_no_supervised_increment`（见 §14）
- 宇宙：47 + 25 + 11 + 6 = **89**（并集，不预先选套）

v2 评审修订：相关一律 **|ρ̄|**；镜像对登记不合并（`v_rs_mom5`↔`c_reversal_5` 存储方向
ρ̄=**−1.000**，属有意反向构念）；增加预热 `lead` 口径；S5 写明逐日 ρ_t + 按日
bootstrap 的实现；披露 minority 门槛的校准序列。

v3 修订（S0 首跑后、重跑前）：第 1 跑 S0 在 **`c_ma10_bias`↔`c_reversal_5` ρ̄=−0.900863**
中止（未注册、非公式镜像）。v3 仅将 S0 中止线改为 **ρ̄≤−0.995**；
[−0.995, −0.90] 记 `competing_pair` 继续，交给 S4.3 极性核心。
S1/S2 已通过：**85 入宇宙、4 出局**（与预登记逐项一致）、3 个语义合并（85→82）。
详见 `GOT_NODE2_CANONICAL_DEDUP_RUN1_20261129.md`。

核心决定（取代旧做法）：

| 维度 | 旧做法 | 冻结规则 |
|---|---|---|
| 宇宙 | 72 未去重 | S2 语义 + S3 **正** identity（ρ̄≥+0.995）先做 |
| 簇数 | 固定 K=10 | **τ=0.90 相关性阈值切断，无 K** |
| 代表 | 训练 IC vs U5 | 结构层零目标；打分用**极性核心**成员等权均值 |
| 缺失 | 填 0.5 | pairwise-complete，不填充 |
| 预热 | 当缺失 | `lead` 剥离；post_cov≥0.80；L=max lead |
| 选择 | 1023 子集 + BH | 单一主假设，无子集枚举 |
| 稳定性 | 无 | 2000× 日 bootstrap，median ARI≥0.70，否则停 |
| 方向 | 未对齐/未取绝对值 | **正 ρ̄** 判 identity，**\|ρ̄\|** 定距离；注册表外 ρ̄≤−0.995 中止 |

预登记的数据质量后果（只读盘点，未读收益）：

| 因子 | 实测 | 结果 |
|---|---|---|
| `high52_prox` | train cov 0.349，lead 228 | 出局（lead>100） |
| `w_fib_retrace` | 从未达到 90% 覆盖 | 出局（真实稀疏） |
| `b_launch_trigger` | 中位 minority 0.003 | 出局（近常数） |
| `v_breakout_quality` | 中位 minority≈0.02 | 出局（稀疏） |
| `maxdd60` | lead 97，post 0.988 | 保留（决定 L≈97） |

预计入宇宙 89→**≈84–85**；全局 burn-in L≈97，相关窗口≈259 日。
**实际：85**（落在预测带内；4 个质量淘汰与预登记逐项一致）。

执行已完成（v3）：S1→S2→S0→S3–S6 跑通，状态 `structure_valid`，结果见 §13。
下一步是评估预注册（单一主假设）；不是继续调 τ/K。

## 13. canonical 去重/聚簇结果（2026-11-29，v3）

- 报告：`GOT_NODE2_CANONICAL_DEDUP_REPORT_20261129.md`
- JSON：`data/_replay/node2_canonical_dedup.json`
- 状态：**structure_valid**
- 链路：89 候选 → S1 **85** → S2 **82** → S3 **80** → τ=0.90 **71 组**

| 阶段 | 结果 |
|---|---|
| S1 出局 | 4：`b_launch_trigger`、`high52_prox`、`w_fib_retrace`、`v_breakout_quality`（与预登记逐项一致） |
| S2 语义合并 | 3：mom20、realized_vol_20、price_position_20；实测 ρ 均 **1.000** |
| S0 镜像 | `c_reversal_5`↔`v_rs_mom5` **−1.000**（注册）；`c_ma10_bias`↔`c_reversal_5` **−0.9009**（competing） |
| S3 统计同一 | 2：`breadth_ad_slope_20`≡`breadth_balance_20`（0.9961）；`b_ad_slope_20`≡`cmf20`（1.0000） |
| S4 聚簇 | **71 组**：63 个单因子组 + 8 个多成员组（7×2 + 1×3），最大组 3，无 conflict |
| C30 极性 | `{c_ma10_bias, c_reversal_5, v_rs_mom5}` → 核心 `{c_ma10_bias, v_rs_mom5}`，丢弃 `c_reversal_5` |
| S5 稳定性 | ARI median **0.909** / P10 **0.823**；簇数 median 71（70–72） |
| τ 敏感性 | 0.85→68（ARI 0.768）；0.95→77（ARI 0.461）；仅诊断 |

**关键结论**：旧的“72 因子压成 10 个代表、49 成员大簇”是固定 K=10 的产物；
在 |ρ|≥0.90 口径下宇宙接近 **71 维**，不是 10 维。最大组仅 3，无 dominant concept。
71 组 ≠ 71 个独立 alpha；绩效评估另立单一主假设预注册，2026 OOS 仍只作诊断。

**下一步**：评估预注册（监督层）——在 71 组 canonical 分数上拟合 `Y_high`，
非负 L2 logistic + purged CV；71 组等权与 `c_ma60_bias` 只作 baseline；
**不做 2^71 子集搜索**；2026 只作 `diagnostic_only`；
确认窗口 = **2026-11-09 之后 ≥60 交易日**或未参与选择的 walk-forward。
接入评分前，`cmf20`/`v_rs_mom5` 必须由生产因子代码提供。

## 14. 监督层结果（2026-11-29）

- 预注册：`GOT_NODE2_CANONICAL_SUPERVISED_PREREGISTRATION_20261129.md`
- 报告：`GOT_NODE2_CANONICAL_SUPERVISED_REPORT_V2_20261129.md`
- 尺度修正：`GOT_NODE2_CANONICAL_SCALE_FIX_ADDENDUM_20261129.md`
- JSON：`data/_replay/node2_canonical_supervised.json`
- 设置：71 组 canonical 分数；有符号 L2 logistic；**尺度修正后** λ=1.0；4 折 purged CV；2026 diagnostic

| 项 | 值 |
|---|---:|
| CV precision@30 | **12.267%**（ma60 12.099%；等权 **12.289%**） |
| 2026 precision@30 | **13.719%**（ma60 16.683%；等权 15.812%） |
| OOS Δ vs ma60 | **−2.965pp**，CI [−7.89, +1.57]，p=0.896 |
| OOS Δ vs 等权 | **−2.094pp**，CI [−5.51, +1.22] |
| 权重 | 71 个全非零；max \|w\|=1.064 |

> **旧读数已作废**：首版 `CV 12.445% / OOS 15.628%` 来自样本权重总和≈1
> 导致的 ~n 倍过正则；修正后连 CV 都低于等权。见
> `GOT_NODE2_CANONICAL_SUPERVISED_REPORT_V2_20261129.md` 与尺度修正说明。

**判定 `stop_no_supervised_increment`**：

1. 修正后 CV 低于等权（12.267% vs 12.289%），仅略高于 ma60；
2. OOS 诊断 −2.97pp vs ma60、−2.09pp vs 等权；样本内 15.755% → 过拟合；
3. 等权本身也低于 ma60 0.87pp → **瓶颈在 71 组特征基，不在线性模型**；
4. 不在 2026 上调 λ/换 GBDT 重挑；继续只走“换特征基 + fresh window”。

首跑因 `y_set` 被误当代码集合触发 one-class 报错；修正为**行索引**后重跑，
本结果有效。生产零改动。

## 15. 模型筛选结果（2026-11-29）

- 预注册：`GOT_NODE2_CANONICAL_MODEL_SCREEN_PREREGISTRATION_20261129.md`
- 报告：`GOT_NODE2_CANONICAL_MODEL_SCREEN_REPORT_20261129.md`
- JSON：`data/_replay/node2_canonical_model_screen_wide.json`（宽网格）、
  `data/_replay/node2_canonical_gbdt_fixed.json`（GBDT 修正）
- 尺度修正：`GOT_NODE2_CANONICAL_SCALE_FIX_ADDENDUM_20261129.md`

| 家族 | CV | 2026 | Δ vs ma60 |
|---|---:|---:|---:|
| **hist_gbdt（fixed 200 轮）** | **12.906%** | **18.694%** | **+2.010pp**（CI [−2.53,+6.20]） |
| elasticnet | 12.859% | 13.786% | −2.898pp |
| topk_l2 (k=20) | 12.336% | 13.283% | −3.400pp |
| l2_logistic | 12.270% | 13.719% | −2.965pp |
| l1_logistic (~40 nz) | 12.270% | 14.104% | −2.580pp |
| regime_l2 | 11.396% | 12.881% | −3.802pp |
| ma60 | 12.099% | 16.683% | — |
| 71 组等权 | 12.289% | 15.812% | — |

**判定**：

1. GBDT 是 CV 最优（12.906%）且 2026 唯一为正（+2.01pp vs ma60、
   +2.88pp vs 等权，后者 CI [0.07,+5.54] 刚过 0）；
2. vs ma60 的 CI 跨 0（p=0.196），2026 已烧、6 族多重比较 →
   **不是确认**，只标记 `eligible_for_fresh_confirmation`；
3. 冻结配置：71 组、depth3/lr0.05/200 轮/l2=1/`early_stopping=False`；
4. 确认窗口：2026-11-09 之后 ≥60 交易日或未参与选择的 walk-forward；
   之前不改生产、不进 shadow；
5. 线性/稀疏/子集（L1 ~40 特征、EN ~65、top20）OOS 全负：选组没救回线性模型；
   唯一正信号来自非线性/交互。

**下一步**：冻结 GBDT 与 71 组，等 fresh window；或换特征基（DDE/涨停/舆情/行业相对）。
不在 2026 上调参/换种子重挑。

## 16. Raw-unit GBDT 诊断（2026-11-29）

- 动机：验证 71 组“组内平均”是否稀释信号
- 报告：`GOT_NODE2_CANONICAL_RAW_UNIT_GBDT_ADDENDUM_20261129.md`
- 脚本/JSON：`scripts/audit_node2_raw_unit_gbdt.py` / `data/_replay/node2_raw_unit_gbdt.json`
- 设置：同 GBDT 配置；特征换成 80 个 canonical 单元原始 rank

| 特征 | CV | 2026 | Δ vs ma60 |
|---|---:|---:|---:|
| 71 组分数 | 12.906% | 18.694% | +2.01pp |
| **80 单元 raw** | **13.713%** | **18.761%** | **+2.08pp** |
| ma60 | 12.099% | 16.683% | — |
| 80 单元等权 | 12.137% | 15.913% | — |

- 组压缩代价：CV **−0.81pp**，OOS **−0.07pp**；不是主瓶颈。
- 2026 CI vs ma60 **[−2.56, +6.48]**，p=0.191；仍不显著。
- **候选更新为 80 单元 GBDT**；仍 `eligible_for_fresh_confirmation`，不是确认。

## 17. 经典信号对照（2026-11-29）

- 报告：`GOT_NODE2_CLASSIC_ALGOS_REPORT_20261129.md`
- 脚本/JSON：`scripts/audit_node2_classic_algos.py` / `data/_replay/node2_classic_algos.json`
- 21 个经典信号（动量/反转/低波/ATR/MA/突破/RSI/MACD/布林/Alpha101/量价）

关键读数：

- `lowvol_60` / `lowvol_20` / `atr_low` 2026 P@30 **21.3% / 21.2% / 20.8%**，
  但 train IC **−0.081 / −0.060 / −0.037** → **regime 翻转**，不可训练；
- 方向稳定的经典：RSI14 17.0%、MACD 16.5%、mom_120 14.5%，均不高于 ma60 多少；
- `rev_5` 2026 IC −0.052、P@30 8.0%，反转失效；
- 纯技术面没有稳定的 20%+ 召回；2026 的低波高读数是防御 regime。

**不采纳**：不在 2026 上选低波；不把 regime 赌注当技术面 alpha。

## 18. Node 2 二分召回门控（2026-11-29）

- 报告：`GOT_NODE2_RECALL_GATE_ADDENDUM_20261129.md`
- 脚本/JSON：`scripts/audit_node2_recall_gate.py` / `data/_replay/node2_recall_gate.json`
- KPI 变更：**Node 2 = recall@K**（K 由 Node 6 预算决定），不再用 top30 precision@30
- 注意：GBDT 输出是 class-balanced **score**，不是校准 P(top30)；
  τ 是 score 阈值；校准只改变概率语义，不改变 recall@K

二分门控（train OOF 选 τ，2026 诊断）：

| train 目标 | τ | 2026 recall | 池大小 | precision |
|---:|---:|---:|---:|---:|
| 70% | 0.425 | 81.4% | 221.9 | 11.0% |
| 80% | 0.392 | 89.0% | 264.7 | 10.1% |
| 90% | 0.347 | 96.4% | 315.0 | 9.2% |

**固定 τ=0.5**：2026 recall **59.0%**，池 **128.5**（P10–P90 109–147），
precision 13.8%；同 K=128 的 ma60 recall 44.2%（GBDT +14.8pp）。
样例 2026-01-05：K=124，12/30，recall 40%。

固定池 recall@K：

| K | GBDT | ma60 | 等权 |
|---:|---:|---:|---:|
| 50 | 28.8% | 23.9% | 23.2% |
| **100** | **50.1%** | 37.4% | 38.2% |
| **150** | **65.2%** | 50.3% | 51.3% |
| 200 | 76.7% | 63.3% | 63.7% |

**判定**：

1. Node 2 的真实召回能力：K=100 覆盖 **50.1%** 的 top30 赢家（ma60 37.4%），
   K=150 覆盖 **65.2%**（ma60 50.3%）；增量 +13–15pp；
2. 80–90% 召回需要 265–315 个候选，池子太大，不是可用操作点；
3. 推荐操作点 **K=100 或 150**；Node 6 在这个池子里做最终 30 的排序/胜率；
4. 2026 仍是 diagnostic; fresh window 才能确认；生产零改动。

## 19. Gap Filter 诊断（2026-11-30）

- 预注册/报告：`GOT_NODE2_GAP_FILTER_PREREGISTRATION_20261130.md` / `GOT_NODE2_GAP_FILTER_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_gap_filter.py` / `data/_replay/node2_gap_filter.json`
- 变体：
  - `nogap`：1=top30，0=其余；
  - `gap30`：1=top30，0=bottom50，剔除 30%–50%；
  - `gap20`：1=top20%，0=bottom50，剔除 20%–50%。

2026 OOS（τ=0.5 + 固定 K）：

| 变体 | top30 K=100 | top30 K=150 | τ=0.5 | 池 | precision |
|---|---:|---:|---:|---:|---:|
| `nogap` | **50.1%** | **65.2%** | **59.0%** | 128.5 | 13.8% |
| `gap30` | 45.6% | 61.5% | 54.2% | 126.7 | 12.8% |
| `gap20` | 32.5% | 46.5% | 48.6% | 158.8 | 9.1% |

**判定**：

1. **H1/H2 均拒绝**：`gap30` 相对 `nogap` K=100 **−4.6pp**、K=150 **−3.7pp**；
   `gap20` 更差（K=100 32.5%，已低于 ma60 的 37.4%）；
2. 剔除 30%–50% 中间带减少训练行 41%，丢掉了决策边界上的临界样本，召回下降；
3. 分月校验**未执行**；整体提升已为负，判定为整体 OOS 拒绝，分月无法改变；
4. **不采纳 Gap Filtering**；保留 top30 + 全部其余负样本；2026 diagnostic，生产零改动。

## 20. 缺失值 / 列采样 / 迭代数消融（2026-11-30）

- 预注册/报告：`GOT_NODE2_MISSING_MF_PREREGISTRATION_20261130.md` / `GOT_NODE2_MISSING_MF_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_missing_mf.py` / `data/_replay/node2_missing_mf.json`
- 协议：89 因子 → 80 单元；公共有效行 195,864；每日 Top-K=100/150；6 变体。

| 变体 | X 缺失率 | OOF K=100 | OOS K=100 | OOS K=150 |
|---|---:|---:|---:|---:|
| `base`（填 0.5, mf=1.0, 200） | 0% | 38.99% | 49.92% | 65.11% |
| `fill_mf07` | 0% | 39.00% | 50.18% | 65.34% |
| `nan` | 1.89% | 38.68% | 50.17% | 65.78% |
| `nan_mf07` | 1.89% | 38.87% | 50.39% | 65.73% |
| `nan_mf07_iter120` | 1.89% | 39.39% | 50.50% | 65.78% |
| `nan_mf07_cov06` | 2.19% | 39.57% | 50.12% | 65.33% |

**判定**：

1. **H1/H2/H3 全部拒绝**：最佳主变体 `nan_mf07` 仅 +0.47pp（K=100），CI 跨 0；
   `nan` K=150 +0.67pp 但 K=100 仅 +0.25pp；无 ≥1pp 收益；
2. **H4/H5 弱成立**：`iter120` +0.12pp、`cov06` −0.27pp，均在 0.5pp 内；
   少树不伤召回，但放宽覆盖率也无收益；
3. **缺失分桶信息量小**：X 中仅 1.89% 为 NaN；S_nan 2.20% vs S_fill 1.69%；
4. **覆盖率无幸存者偏差**：<0.8 的 2,006 行 Y=1 8.57%，全样本 8.49%；
5. **固定 τ 池子实际 p10–p90 为 109–147**，不是 50–200；target recall 70/80/90
   的 222/265/315 是按目标设计；推理已统一为每日 Top-K；
6. **lambdarank 未测**：环境无 lightgbm，引入依赖需批准；时间有序 early stopping 同样另立预注册；
7. 维持 `base`；2026 diagnostic，生产零改动。

## 21. 去重 77 + 事件因子表示（2026-11-30）

- 预注册/报告：`GOT_NODE2_DEDUP_EVENT_PREREGISTRATION_20261130.md` / `GOT_NODE2_DEDUP_EVENT_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_dedup_event.py` / `data/_replay/node2_dedup_event.json`
- 协议：80 单元；公共有效行 198,228；每日 Top-K；4 变体。

| 变体 | 特征 | X 缺失 | OOS K=100 | OOS K=150 |
|---|---:|---:|---:|---:|
| `base80` | 80 | 0% | 50.13% | 65.23% |
| `dedup77` | 77 | 0% | **50.49%** | 65.18% |
| `event86` | 86 | 4.74% | 49.70% | 64.92% |
| `both83` | 83 | 4.91% | 49.77% | 65.01% |

**判定**：

1. **H1 成立**：`dedup77` K=100 +0.35pp、K=150 −0.05pp，均 ≤0.5pp 退化；
   移除 `c_reversal_5` / `vwap_dev20` / `breadth_price_divergence_5` 安全，
   **80 → 77 可作为简化默认**；
2. **H2/H3 拒绝**：`event86` K=100 −0.44pp、K=150 −0.30pp；`both83` −0.37/−0.22；
   事件 trigger + intensity 表示反而略降，月度也不稳健；
3. 原因：原 midrank 已保留触发/未触发切分，binary trigger 重复；intensity 的 NaN
   与 trigger 冗余；86 列稀释了深度 3 树的维度预算；
4. 事件因子的瓶颈是信号稀疏，不是 fillna；下一步应测“整体移除事件因子”或“只留
   binary trigger”，不是继续加列；
5. 2026 diagnostic；fresh window 才能确认；生产零改动。

## 22. 单模型容量控制（2026-11-30）

- 预注册/报告：`GOT_NODE2_CAPACITY_PREREGISTRATION_20261130.md` / `GOT_NODE2_CAPACITY_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_capacity.py` / `data/_replay/node2_capacity.json`
- 协议：dedup77；同一行集 198,228；4 折/embargo/标签；每日 Top-K。

| 变体 | depth | iter | leaves | l2/min_leaf | OOF K=100 | OOS K=100 | OOS K=150 |
|---|---:|---:|---:|---|---:|---:|---:|
| `base77` | 3 | 200 | 31 | 1/20 | **39.16%** | **50.49%** | **65.18%** |
| `d5_200` | 5 | 200 | None | 1/20 | 36.84% | 44.76% | 61.11% |
| `d5_800` | 5 | 800 | None | 1/20 | 33.69% | 37.34% | 52.31% |
| `d6_800` | 6 | 800 | None | 1/20 | 31.58% | 34.79% | 48.73% |
| `d3_800` | 3 | 800 | 31 | 1/20 | 36.56% | 46.30% | 61.62% |
| `d5_800_reg` | 5 | 800 | None | 10/50 | 34.13% | 39.78% | 53.82% |

**判定**：

1. **H1 拒绝，容量有害**：所有加深/加树变体均显著低于 base77；
   K=100 退化 **−4.19 到 −15.70pp**；容量对齐 `d3_800` 也 −4.19pp；
2. 正则化只能缓解、不能挽回：`d5_800_reg` 仍 −10.70pp；
3. OOF 与 OOS 同时下降，不是单纯 OOS 过拟合；容量增加把训练目标带偏；
4. **容量前提被证伪，但正样本聚簇本身未测**：后续 ARI 通过、专家 A/B
   仍失败（见 §23）；容量控制不能证明聚簇无效，专家对照才是否决依据；
5. `max_leaf_nodes` 已按 depth 5/6 设为 None；不是叶子截断问题；
6. lambdarank 仍未跑（lightgbm 未安装）；目标函数对齐比加容量更合理；
7. 2026 diagnostic；生产零改动。

## 23. 正样本聚簇专家 A/B（2026-11-30）

- 预注册/报告：`GOT_NODE2_POSITIVE_EXPERT_PREREGISTRATION_20261130.md` / `GOT_NODE2_POSITIVE_EXPERT_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_positive_expert.py` / `data/_replay/node2_positive_expert.json`
- 协议：dedup77；per-fold PCA15 + GMM(K=3)，`b_vol20` 均值对齐；
  聚簇专家 vs 同规模随机分组专家（3 seeds）；balanced/fixed 权重；
  Rank-Max 主，Union-Quota 辅。

| 变体 | OOF K=100 | OOS K=100 | OOS K=150 |
|---|---:|---:|---:|
| `base77` | **39.16%** | **50.49%** | **65.18%** |
| `cluster_bal` | 33.88% | 43.25% | 57.94% |
| `cluster_fix` | 34.74% | 44.96% | 59.46% |
| 随机 `bal` 均值 | 38.45% | 49.06% | 64.64% |
| 随机 `fix` 均值 | 39.56% | 49.76% | 65.09% |

**判定**：

1. **H1 拒绝**：聚簇专家 vs base OOS K=100 −5.53 到 −7.24pp；
   vs 随机分组专家 −4.80 到 −6.70pp；90% CI 全部为负；
2. OOF 同向，3 seeds 不改变结论；
3. balanced 权重放大再低 1.5–1.7pp，但 fixed 仍远低于随机/base：
   问题在边界划分，不是权重；
4. Union-Quota 未救回（42.76/44.82 vs 43.25/44.96）；不是融合方式问题；
5. ARI 稳定只证明簇可复现，不证明簇与 Top-K 判别边界对齐；
6. 随机专家接近 base（K=150 差 −0.09pp），说明多专家本身不增益；
7. 关闭正样本聚簇专家路线；下一步转向容量收紧（depth≤3、iter≤200）
   与目标函数对齐（截断效用回归 / lambdarank）；
8. 2026 diagnostic；生产零改动。

## 24. 反向容量网格（2026-11-30）

- 预注册/报告：`GOT_NODE2_SHRINKAGE_PREREGISTRATION_20261130.md` / `GOT_NODE2_SHRINKAGE_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_shallow_grid.py` / `data/_replay/node2_shallow_grid.json`
- 8 个变体：depth2×{100,150,200}；depth3×{50,80,120,150}；depth3 lr0.03×150。

| 变体 | OOS K=100 | OOS K=150 | Δ K=100（90% CI） | BH q=0.10 |
|---|---:|---:|---:|---:|
| `base77` | **50.49%** | **65.18%** | — | — |
| `d2_100` | 50.62% | 65.44% | +0.13pp（−1.40, +1.75） | 否 |
| `d2_150` | **51.12%** | **66.06%** | **+0.64pp（−0.49, +1.83）** | 否 |
| `d2_200` | 50.90% | 65.83% | +0.42pp（−0.72, +1.64） | 否 |
| `d3_50` | 49.90% | 65.29% | −0.59pp（−1.89, +0.74） | 否 |
| `d3_80` | 50.13% | 65.53% | −0.35pp（−1.22, +0.55） | 否 |
| `d3_120` | 50.39% | 65.31% | −0.10pp（−0.75, +0.52） | 否 |
| `d3_150` | 50.69% | 65.53% | +0.20pp（−0.29, +0.67） | 否 |
| `d3_lr03_150` | 50.07% | 65.76% | −0.42pp（−1.24, +0.45） | 否 |

**判定**：

1. **无变体通过预注册门槛**；base77 保留；
2. `d2_150` 点估计最高（K100 +0.64pp、K150 +0.89pp），但 90% CI 跨 0，
   BH 未通过；只能作为下一轮候选；
3. depth2 三点 OOS/OOF 同向略优，方向一致但幅度不显著；
4. depth3 的 iter 曲线平/噪声，未见 200 轮明显过拟合；
5. 不做“挑 `d2_150` 直接切生产”的事后选择；
6. 2026 diagnostic；生产零改动。

## 25. 截断效用回归（2026-11-30）

- 预注册/报告：`GOT_NODE2_UTILITY_REGRESSION_PREREGISTRATION_20261130.md` / `GOT_NODE2_UTILITY_REGRESSION_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_utility_regression.py` / `data/_replay/node2_utility_regression.json`
- 目标：每日 `U5` 排序，Top1–10=1.0、11–30=0.6、31–60=0.15、其余 0；
  HGBRegressor `squared_error`，无额外样本权重。

| 变体 | OOF K=100 | OOS K=100 | OOS K=150 |
|---|---:|---:|---:|
| `base77` | 39.16% | **50.49%** | **65.18%** |
| `clf_nan` | 39.35% | 49.97% | 65.63% |
| `reg_fill05` | **40.08%** | **51.31%** | **65.70%** |
| `reg_nan` | 39.92% | 51.14% | 65.93% |

相对 base：

| 变体 | K=100 Δ（90% CI） | K=150 Δ（90% CI） | p 单侧 | BH q=0.10 |
|---|---:|---:|---:|---:|
| `reg_fill05` | +0.82pp（−0.17, +1.88） | +0.52pp（−0.35, +1.46） | 0.0825 | 否 |
| `reg_nan` | +0.65pp（−0.43, +1.75） | +0.75pp（−0.38, +1.88） | 0.1735 | 否 |
| `clf_nan` | −0.52pp（−1.30, +0.23） | +0.45pp（−0.12, +1.02） | 0.864 | 否 |

**判定**：

1. **主假设未通过预注册门槛**；base77 保留；
2. `reg_fill05` 是迄今最高点估计（K100 +0.82pp、K150 +0.52pp），
   OOF 也 +0.91/+1.69pp；但 CI 跨 0、BH 未通过；
3. `reg_nan` 相对 `clf_nan` K100 +1.17pp 显著，但 K150 不显著，且相对 base
   p=0.1735；不能单独归因目标函数；
4. 取消 fillna 单独无改善（`clf_nan` K100 −0.52pp）；
5. 目标函数对齐是**有希望但未证实**的方向；下一轮可预注册
   “截断效用 + depth2/150”或“截断效用 + 时间衰减”，不能把点估计当通过；
6. 2026 diagnostic；生产零改动。

## 26. 下一轮组合预注册（2026-11-30）

- 文档：`GOT_NODE2_COMBINATION_PREREGISTRATION_20261130.md`
- 4 个变体：`reg_d2_150`、`reg_d2_150_decay`（半衰期 250）、
  `rank_delta`（Fold 0 训练内选 15 核心因子，3d/5d 排名增量）、
  `regime_ctx`（全市场收益离散度/量能/头部动量集中度，252 日滚动分位）；
- 同一折法/OOS 协议；4 个变体对 OOS K=100 做 BH q=0.10；
- 主指标 K=100，K=150 不低于 base 0.5pp；
- 不扩展网格，不叠加组合；lambdarank 需另行批准 lightgbm；
- 状态：**已预注册，待跑**；生产零改动。

## 27. 组合与信息增量（2026-11-30）

- 预注册/报告：`GOT_NODE2_COMBINATION_PREREGISTRATION_20261130.md` / `GOT_NODE2_COMBINATION_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_combination.py` / `data/_replay/node2_combination.json`
- 4 个变体：`reg_d2_150`、`reg_d2_150_decay`（H=250）、
  `rank_delta`、`regime_ctx`；同一折法/OOS。

| 变体 | OOF K=100 | OOS K=100 | OOS K=150 | Δ K=100（90% CI） | p | BH |
|---|---:|---:|---:|---:|---:|---:|
| `base77` | 39.16% | **50.49%** | **65.18%** | — | — | — |
| `reg_d2_150` | 40.24% | 50.75% | 65.51% | +0.27pp（−1.24, +1.83） | 0.389 | 否 |
| `reg_d2_150_decay` | **40.47%** | **51.59%** | **65.80%** | **+1.11pp（−0.15, +2.39）** | 0.0725 | 否 |
| `rank_delta` | 39.20% | 49.70% | 64.34% | −0.79pp（−1.71, +0.15） | 0.914 | 否 |
| `regime_ctx` | 37.96% | 48.19% | 64.34% | −2.29pp（−4.02, −0.51） | 0.986 | 否 |

**判定**：

1. **无变体通过 BH**；base77 保留；
2. `reg_d2_150_decay` 是最强候选：K100 +1.11pp、K150 +0.62pp、
   OOF +1.31/+1.46pp、月度 8/11；但 CI 下界为负、BH 未过；
3. `reg_d2_150` 单独仅 +0.27/+0.34pp；时间衰减再贡献约 +0.84pp，
   主要增益来自近期样本加权，不是 depth2；
4. `rank_delta` 失败：Fold0 选出的 Top15 主要是低波/波动/趋势因子，
   3d/5d 排名增量无信息增量；
5. `regime_ctx` 失败且 K100 −2.29pp：全市场上下文没有帮助；
6. 不做事后挑 `reg_d2_150_decay` 切生产；下一步应预注册独立复现/
   更大 holdout，不继续加特征；
7. 2026 diagnostic；生产零改动。

## 28. 时间衰减独立验证（2026-11-30）

- 预注册/报告：`GOT_NODE2_DECAY_VALIDATION_PREREGISTRATION_20261130.md` / `GOT_NODE2_DECAY_VALIDATION_REPORT_20261130.md`
- 脚本/JSON：`scripts/audit_node2_decay_validation.py` / `data/_replay/node2_decay_validation.json`
- 3 变体：`base77`、`base77_decay`、`reg_d2_150_decay`；
  静态单次拟合 + 季度 WF（5 日 embargo，OOS 不变）。

**静态**：

| 变体 | OOS K=100 | OOS K=150 |
|---|---:|---:|
| `base77` | **50.49%** | **65.18%** |
| `base77_decay` | 50.62% | 65.85% |
| `reg_d2_150_decay` | **51.59%** | 65.80% |

**季度 WF**：

| 变体 | OOS K=100 | OOS K=150 | Δ K=100（90% CI） | Δ K=150（90% CI） |
|---|---:|---:|---:|---:|
| `base77` | **50.05%** | **65.11%** | — | — |
| `base77_decay` | 49.28% | 63.57% | −0.77pp（−1.63, +0.03） | −1.54pp（−2.46, −0.72） |
| `reg_d2_150_decay` | 49.60% | 63.55% | −0.45pp（−1.60, +0.75） | −1.56pp（−2.70, −0.42） |

**判定**：

1. **时间衰减候选失败**；base77 保留；
2. 静态 `reg_d2_150_decay` +1.11pp，但 WF −0.45pp；静态增益不能跨 refit 频率复现；
3. `base77_decay` WF K150 −1.54pp、CI 全负：decay 在滚动重训下稳定伤害；
4. `base77` 静态 50.49/65.18、WF 50.05/65.11，是唯一两协议都不被击穿的基线；
5. 不切生产；不做事后挑静态赢家；后续应换独立窗口/更长历史；
6. 2026 diagnostic；生产零改动。
