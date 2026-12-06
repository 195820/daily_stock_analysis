# Node 2 加权多因子复合 V2 执行报告（2026-11-26）

> 预注册：[`GOT_NODE2_WEIGHTED_COMPOSITE_V2_PREREGISTRATION_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_V2_PREREGISTRATION_20261126.md)（执行前冻结；§3.3 在全量执行前有一次已披露修订）
> 读数：[`data/_replay/node2_weighted_composite_v2.json`](../../../../data/_replay/node2_weighted_composite_v2.json)
> 脚本：[`scripts/audit_node2_weighted_composite_v2.py`](../../../../scripts/audit_node2_weighted_composite_v2.py)
> 测试：[`tests/test_node2_weighted_composite_v2.py`](../../../../tests/test_node2_weighted_composite_v2.py)（6 passed）
> 性质：**exploratory**；本轮不切生产、不写生产模型卡、不新增开关。

## 1. 结论

**STOP —— 停止规则 1（V2 §8.1）：launch/accel 簇（簇 7）在 20 次块 bootstrap 中仅 10 次产出代表（10/20 < 16/20）。**

- 经济内容稳定性通过：`content_jaccard_median = 0.8409 ≥ 0.60`；
- 单簇代表率失败：簇 7 = 10/20；其余 4 簇均 20/20；
- 精确代表 key 的 Jaccard 仅 **0.4722**（诊断项）——若沿用 V1 的精确 key 闸会直接失败，
  说明 V1 的 stop 确实部分是「同簇换代表」的度量伪影；V2 把它降为诊断后，剩下的失败是
  **真实信号**：launch/accel 簇在牛/熊两边不能稳定 IC>0。
- **修订是 verdict-neutral 的**：按修订前的精确 key 闸（0.4722 < 0.60）同样会 stop；
  修订只是把停点从「代表 key 层」移到「簇层」，没有把一次失败改判为通过。
- 两个现象必须分开看：
  - **簇 6（动量/价量，23 成员）**：代表 key 频率 9/20，但簇代表率 20/20 —— 纯 tie-break
    伪影（同簇成员高度相关，换谁都不改变经济内容）；
  - **簇 7（launch/accel，7 成员）**：簇代表率本身 10/20 —— 真实的弱信号不稳定
    （代表牛市 IC 0.0187，重采样跨 0 时整簇消失）。
- 未拟合最终模型（`fold_selection=[]`、`final=null`），**holdout 未读**，未切生产。

## 2. 与 V1 的差异（只改因子确认/稳定性）

| 项 | V1 | V2 |
|---|---|---|
| 因子确认次数 | 每个 outer fold 重做 | **完整 80% dev 一次** |
| 筛选标签 | `quiet8` 二分类 AUC | **N=5 连续前向收益 rank IC** |
| 稳定性度量 | 5 折代表集精确 key Jaccard | **块 bootstrap 簇内容 Jaccard + 簇代表率** |
| 权重/切分/主判据 | — | 完全沿用 V1 |

V1 的失败读数（Jaccard 0.500、代表 2/2/4/5/5、大动量簇 `c_mom10` 熊 AUC 0.480/0.483/0.572/0.501/0.522）
表明问题主要在确认口径，而不是因子/模型本身；V2 只替换这部分。

## 3. 全局因子确认（379 个确认日）

- 47/47 因子覆盖率 ≥80%。
- 聚类：10 簇（average linkage，signed Spearman，跨日平均）。
- 5 簇无「pooled/bull/bear IC 均 >0」的成员 → 整簇淘汰（簇 1/3/4/5/10）。
- 5 个代表：

| 簇 | 代表 | 覆盖 | IC pooled | IC bull | IC bear | 精确 key 频率 | 簇代表率 |
|---|---|---|---|---|---|---|---|
| 2 | `b_ambush_accumulation_score` | 100% | 0.0669 | 0.0545 | 0.0921 | 20/20 | 20/20 |
| 6 | `b_ad_confirm` | 100% | 0.0417 | 0.0478 | 0.0292 | 9/20 | 20/20 |
| 7 | `d_volume_price_score` | 100% | 0.0390 | **0.0187** | 0.0802 | 9/20 | **10/20** |
| 8 | `b_ambush_probe_score` | 100% | 0.0688 | 0.0460 | 0.1149 | 20/20 | 20/20 |
| 9 | `b_launch_trigger` | 100% | 0.0651 | 0.0332 | 0.1299 | 20/20 | 20/20 |

簇 7 成员（7 个）：`b_fast_3d_change`, `b_launch_volume_ratio`, `b_rrg_momentum_5`,
`breadth_thrust_10`, `c_accel_5_20`, `c_ma5_bias`, `d_volume_price_score`。
其代表 `d_volume_price_score` 的牛市 IC 只有 0.0187，接近 0；重采样到 IC≤0 的样本时整簇无代表。
这是失败的直接原因，不是聚类匹配问题（`matched_cluster_jaccard_median = 1.0`）。

簇 6（23 个成员，动量/价量主体）内容始终稳定（簇代表率 20/20），但代表 key 在
`b_ad_confirm` 与其他成员之间反复切换（9/20）——这正是 V1 精确 key 闸误杀的形态。

## 4. 稳定性读数

| 指标 | 读数 | 门限 | 结果 |
|---|---|---|---|
| `content_jaccard_median` | **0.8409** | ≥0.60 | 通过 |
| `cluster_representation` | 20/20, 20/20, **10/20**, 20/20, 20/20 | 每簇 ≥16/20 | **失败（簇 7）** |
| `rep_jaccard_median`（诊断） | 0.4722 | — | — |
| `matched_cluster_jaccard_median`（诊断） | 1.0000 | — | — |
| bootstrap 簇数 | 20 次均 10 簇 | 9–12 | 通过 |
| 精确 key `rep_frequency`（诊断） | 20/20, 9/20, 9/20, 20/20, 20/20 | — | — |

块 bootstrap：dev 内按 regime 分层，块长 20 个交易日，B=20，seed 42；确认集 379 日。

## 5. 权重、CV 与 holdout

| 阶段 | 状态 |
|---|---|
| 外层折内层选 N/λ | 未执行（稳定性闸先停止） |
| 非负 logistic 拟合 | 未执行 |
| 最终拟合 / 模型卡 | 未执行 |
| holdout | **未执行、未读** |

## 6. 判定对照

| # | 停止规则 | 状态 |
|---|---|---|
| 1 | V2 稳定性闸（content Jaccard 或簇代表率） | **触发（簇 7：10/20）** |
| 2 | 内层 CV 的 N/λ 不稳定 | 未执行 |
| 3 | OOS 主判据 CI95 下界 ≤0 | 未读 |
| 4 | 牛/熊任一边显著为负 | 未读 |
| 5 | top5 alpha 显著为负 | 未读 |
| 6 | 需要看 holdout 才能决定 | 未发生 |

## 7. 口径与偏离

1. **确认集边界**：确认集 = dev 中「N=5 标签窗口不触达 holdout」的日期（首个 holdout 日前 5 个
   交易日截断）。由于牛/熊 holdout 起点不同，实际从 449 个 dev 日中剔除 70 个较晚的熊 dev 日，
   剩 379 日；这是保守的防前视口径，不是数据缺失。
2. **§3.3 修订（全量执行前披露）**：初稿把精确 key Jaccard/频率作门、簇级匹配作诊断；因其惩罚
   同簇 tie-break（V1 已知伪影），改为簇内容 Jaccard + 簇代表率作门，精确 key 降为诊断。
   门限数值（0.60、16/20）与 V1 相同，未放宽。
3. **IC 定义**：日截面 Spearman（方向调整后的因子百分位 vs N=5 连续前向收益），跨日等权平均；
   缺失成对排除；只用于因子筛选，不参与权重拟合/判定。
4. **代表选择**：覆盖率优先，其次公式简单度/长度/因子名；pooled、bull、bear IC 必须均 >0。
5. **holdout 状态**：study-local 未读；但 period 与既有研究重叠（熊段同 model probe OOS，
   牛段在 factor ceiling OOS 窗口内），因此本轮标注 exploratory，不自动切生产。
6. **未做的事**：不合并簇、不删除簇 7 后继续、不调 IC 阈值、不调 10 簇、不看 holdout。

## 8. 产物

| 产物 | 路径 |
|---|---|
| V2 预注册 | `docs/got/plans/GOT_NODE2_WEIGHTED_COMPOSITE_V2_PREREGISTRATION_20261126.md` |
| V2 脚本 | `scripts/audit_node2_weighted_composite_v2.py` |
| V2 读数 | `data/_replay/node2_weighted_composite_v2.json` |
| V2 测试 | `tests/test_node2_weighted_composite_v2.py`（6 passed） |
| V1 报告（对照） | `docs/got/plans/GOT_NODE2_WEIGHTED_COMPOSITE_REPORT_20261126.md` |
| 模型卡/开关 | 未生成/未新增 |

数据 hash 与 V1 相同：board `1f7a0283…d9137`，index `a88e68cb…75284a`。

## 9. 下一步（V3 已执行：合并后稳定性通过、holdout 失败）

> 后续：V3（[`..._V3_REPORT_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md)）按方案 1 合并簇 6+7；
> 稳定性闸通过（4 簇均 20/20），但 holdout quiet8 15.72% vs baseline 28.31%（差 −12.59pp，
> CI [−27.05,+1.17]）、bull −25.05pp → stop。复合线关闭，生产继续 `ma60_bias`。

## 9b. 当时列的候选（保留原文）

V2 把失败定位到一个具体经济簇（launch/accel，簇 7），而不是整个因子集：

- 簇 2/6/8/9（埋伏吸筹、动量/价量、ambush probe、launch trigger）内容与代表均稳定；
- 簇 7 的牛市 IC≈0.019，是真实弱信号，重采样跨 0 时整簇消失。

若继续，建议的新预注册（择一，不得混用）：

1. **簇合并**：把簇 6 与簇 7 合并（同属 launch/动量族），切 9 簇，再跑同一套稳定性闸；
2. **信号门槛**：代表 IC 用「单侧 bootstrap CI 下界 >0」替代点估计 >0，直接淘汰弱簇；
3. **接受 4 簇**：只用 4 个稳定簇拟合一版，明确标注为「缩减因子集」的新假设。

三者都会改变因子集/门槛，必须在新的预注册里先冻结；本轮 holdout 未被读取，仍可作为
下一次的独立评估集（但需承认 program-level 重叠）。
