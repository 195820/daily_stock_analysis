# Node 2 加权多因子复合 V3 执行报告（2026-11-26）

> 预注册：[`GOT_NODE2_WEIGHTED_COMPOSITE_V3_PREREGISTRATION_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_V3_PREREGISTRATION_20261126.md)（执行前冻结）
> 读数：[`data/_replay/node2_weighted_composite_v3.json`](../../../../data/_replay/node2_weighted_composite_v3.json)
> 脚本：[`scripts/audit_node2_weighted_composite_v3.py`](../../../../scripts/audit_node2_weighted_composite_v3.py)
> 测试：[`tests/test_node2_weighted_composite_v3.py`](../../../../tests/test_node2_weighted_composite_v3.py)（V1+V2+V3 合计 24 passed）
> 性质：**exploratory**；未切生产、未写生产模型卡、未新增开关。

## 1. 结论

**STOP —— 停止规则 3/4：holdout `quiet8` recall@30 配对差 CI95 下界 = −0.2705 ≤ 0；
bull guardrail 显著为负（−25.05pp，CI [−38.86, −12.73]）。**

- 稳定性闸通过：合并后的 4 个簇（2、6、8、9）代表率均 **20/20**；分区漂移检查通过；
  N/λ 众数稳定（N=5 3/5、λ=0.01 3/5）。
- 但最终 4 因子非负 logistic 在 holdout 上明显弱于生产 `ma60_bias` baseline：
  **15.72% vs 28.31%**，配对差 −12.59pp；bull 段 −25.05pp 且 CI 完全在 0 以下。
- `abs8` 同向更差（−22.13pp）；top5 alpha 不显著为负（+0.23% CI [−0.47%, +0.90%]）。
- 训练集 AUC 仅 **0.4778**（<0.5），只有两个因子获得非零权重——模型连 in-sample 的
  quiet8 排序都没学到。
- 未切生产；`GOT_NODE2_WEIGHTED` 未新增；`ma60_bias` 仍是生产主键。

**至此 V1→V2→V3 的复合线关闭**：不是因子集不稳定（V2/V3 已修到稳定），而是
**稳定后的 4 因子复合仍打不过单因子 `c_ma60_bias`**。

## 2. 因子确认（V3）

- 47/47 覆盖率 ≥80%；确认集 379 日；V2 的 10 簇重算后与冻结清单完全一致
  （`drift6=True`、`drift7=True`）。
- 合并簇 6+7 → 9 簇；5 簇无正 IC 成员淘汰（1/3/4/5/10）。
- 4 个代表：

| 簇 | 代表 | 覆盖 | IC pooled | IC bull | IC bear | 精确 key 频率（诊断） | 簇代表率 |
|---|---|---|---|---|---|---|---|
| 2 | `b_ambush_accumulation_score` | 100% | 0.0669 | 0.0545 | 0.0921 | 20/20 | 20/20 |
| 6+7 | `d_volume_price_score` | 100% | 0.0390 | **0.0187** | 0.0802 | **8/20** | 20/20 |
| 8 | `b_ambush_probe_score` | 100% | 0.0688 | 0.0460 | 0.1149 | 20/20 | 20/20 |
| 9 | `b_launch_trigger` | 100% | 0.0651 | 0.0332 | 0.1299 | 20/20 | 20/20 |

合并让簇 6+7 的**簇代表率**从 V2 的 10/20 升到 20/20（借簇 6 的稳定成员），但
**代表 key 仍是覆盖率/公式 tie-break 选出的 `d_volume_price_score`（精确 key 仅 8/20）**。
V3 的稳定性闸按预注册只看簇代表率，因此通过；该 key 的弱牛市 IC 在 holdout 上暴露。

## 3. CV 与最终模型

外层 5 折（固定 V3 代表，选 N/λ）：

| 折 | N | λ | CV recall@30 | CV 配对差（模型−baseline） |
|---|---|---|---|---|
| 1 | 5 | 1.0 | 14.28% | −7.38pp [−20.03, +1.29] |
| 2 | 20 | 0.01 | 13.74% | +4.40pp [−4.02, +13.25] |
| 3 | 20 | 0.1 | 12.82% | −1.69pp [−6.06, +2.84] |
| 4 | 5 | 0.01 | 12.18% | −18.16pp [−35.24, −0.81] |
| 5 | 5 | 0.01 | 12.74% | −8.60pp [−25.63, +6.18] |

合计 CV（190 个容量日）：模型 **11.73%** vs baseline **23.68%**，差 **−11.95pp**
CI [−20.44, −3.99]。N/λ 众数：N=5（3/5）、λ=0.01（3/5），通过稳定性规则。

最终模型（完整 80%，N=5，λ=0.1）：

| 因子 | 权重 |
|---|---|
| `d_volume_price_score` | 0.01747 |
| `b_ambush_probe_score` | 0.01198 |
| `b_ambush_accumulation_score` | 0 |
| `b_launch_trigger` | 0 |
| intercept | −0.01486 |

`train_auc = 0.4778`，`train_logloss = 0.6931`（接近常数预测）。in-sample quiet8：
模型 11.86%，差 −14.47pp CI [−23.30, −6.73]。

## 4. Holdout（只读一次）

| 指标 | 模型 | baseline | 配对差 / CI |
|---|---|---|---|
| quiet8 recall@30（44 日） | **15.72%** | **28.31%** | **−12.59pp [−27.05, +1.17]** |
| bull（27 日） | — | — | **−25.05pp [−38.86, −12.73]（显著为负）** |
| bear（17 日） | — | — | +7.21pp [−3.58, +17.65] |
| abs8 recall（74 日） | 18.75% | 40.88% | −22.13pp [−32.22, −11.61] |
| top5 alpha（44 日） | +0.23% | +1.75% | −1.52pp [−4.98, +1.41] |
| AUC / logloss | 0.4814 / 0.6931 | — | — |

主判据 CI 下界 −0.2705 ≤ 0；bull guardrail CI 上界 −0.1273 < 0；bear 与 top5 通过。

## 5. 判定对照

| # | 停止规则 | 状态 |
|---|---|---|
| 1 | 分区漂移 | 通过（簇 6/7 成员完全一致） |
| 2 | 稳定性闸（簇代表率 ≥16/20） | 通过（2/6/8/9 均 20/20） |
| 3 | N/λ 不稳定 | 通过（N=5 3/5、λ=0.01 3/5） |
| 4 | OOS 主判据 CI95 下界 ≤0 | **触发（−0.2705）** |
| 5 | 牛/熊任一边显著为负 | **触发（bull −25.05pp）** |
| 6 | top5 alpha 显著为负 | 通过（CI 上界 +1.41% >0） |
| 7 | 需要看 holdout 才能决定 | 未发生 |

## 6. 为什么失败（证据层）

1. **稳定的因子集 ≠ 有效的排序键**。V3 的簇代表率全部 20/20，但合并簇最终选中的
   `d_volume_price_score` 精确 key 频率只有 8/20；其牛市 IC 0.0187 是弱信号。
   预注册的“覆盖率优先 + 公式简单度”tie-break 把弱 key 推到了模型里。
2. **IC 小且与 recall@30 不同目标**。四个代表的 pooled IC 0.039–0.069，但
   quiet8 recall 由少数强动量板块驱动；`ma60_bias` 单因子在 holdout 的 28.31% 远高于
   复合模型的 15.72%。
3. **非负 logistic 在 4 个高度相关特征上没有可分配的信号**：两个权重为 0，
   in-sample AUC 0.478 < 0.5，说明模型没有学到稳定的排序关系。
4. 牛段显著为负、熊段为正——复合模型在牛市跑输 `ma60_bias`，在熊市略好但不足以抵消。
   这是“稳定但无效”，不是“过拟合”。

## 7. 口径与偏离

1. V3 合并成员来自 V2 dev 分区（2026-11-26），已在预注册 §3 冻结；确认集重算分区与
   冻结清单完全一致（无漂移）。
2. 确认集 379 日（dev 449 日剔除标签窗口触达 holdout 的 70 个较晚熊 dev 日）。
3. 稳定性闸为**固定 V3 分区**（V2 已证簇结构稳定：content 0.8409、匹配簇 Jaccard 1.0），
   只重采样 IC/覆盖率；这是 V3 与 V2 的唯一稳定性口径差异。
4. 本轮为 V1/V2 后的第三次假设，holdout 期间与既有研究重叠；结论标注 exploratory，
   不自动切生产。
5. 修复了 V1 遗留的逐日指标结构 bug（`_cv_metrics` 曾把统计摘要当逐日字典；
   V1/V2 在因子闸即停止，未触发；V3 已触达并修正）。V1/V2 的冻结读数不受影响。

## 8. 产物

| 产物 | 路径 |
|---|---|
| V3 预注册 | `docs/got/plans/GOT_NODE2_WEIGHTED_COMPOSITE_V3_PREREGISTRATION_20261126.md` |
| V3 脚本 | `scripts/audit_node2_weighted_composite_v3.py` |
| V3 读数 | `data/_replay/node2_weighted_composite_v3.json` |
| V3 测试 | `tests/test_node2_weighted_composite_v3.py`（V1+V2+V3 24 passed） |
| 前序 | V1 report（stop @ 精确 key）、V2 report（stop @ launch 簇代表率） |
| 模型卡/开关 | 未生成/未新增 |

## 9. 结论与后续

- **复合线关闭**：在 47 因子、10/9 簇、非负 logistic、K=30、quiet8 的冻结框架内，
  V1 因子不稳定、V2 单簇不稳定、V3 稳定后 OOS 无效。生产继续使用 `c_ma60_bias` 主键。
- 不再用同一 holdout 做第四次重试；若未来重启，必须是**新样本/新预注册**，
  且优先考虑：
  1. 用**簇均值分**代替单代表（消除 tie-break 把弱 key 推入模型的问题）；
  2. 以 **top-30 recall 为目标直接优化**（而非先 IC 筛选、再 logistic）；
  3. 把精力转到 Node 6 的 top5 alpha（当前真正的收益瓶颈）。
- 本轮 holdout 已读；不得再用它做任何选择。
