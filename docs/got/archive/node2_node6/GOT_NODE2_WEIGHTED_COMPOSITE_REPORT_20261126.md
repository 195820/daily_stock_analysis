# Node 2 加权多因子复合执行报告（2026-11-26）

> 预注册：[`GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md)（执行前冻结，本报告只回填读数）
> 读数：[`data/_replay/node2_weighted_composite.json`](../../../../data/_replay/node2_weighted_composite.json)
> 脚本：[`scripts/audit_node2_weighted_composite.py`](../../../../scripts/audit_node2_weighted_composite.py)
> 测试：[`tests/test_node2_weighted_composite.py`](../../../../tests/test_node2_weighted_composite.py)（13 passed）

## 1. 结论

**STOP —— 停止规则 1（§8.1）：因子集跨折 Jaccard 中位数 0.500 < 0.60。**

- 未拟合最终模型（`fold_selection=[]`、`final=null`）；
- 未读 holdout，未产生 OOS 读数；
- 未新增影子线，未切生产，未新增 `GOT_NODE2_WEIGHTED` 开关；
- 未回看 holdout 调因子、N、λ 或权重。

## 2. 样本与基线

| 项 | 读数 |
|---|---|
| 板块缓存 | 358 板，2024-06-18 ~ 2026-11-09（581 个共同日历日） |
| 可用截面日 | **561 日**（前 20 个熊市日不足 21 根，无法构成 Node 2 截面） |
| 行数 | 198,228 行 × 47 因子 |
| regime（000300.SH MA60） | **bull 324 / bear 237** |
| dev / holdout（牛） | 259 / 65 |
| dev / holdout（熊） | 190 / 47 |
| quiet8 正例（N=5/10/20） | 2,252 / 7,231 / 15,828 |
| 生产 baseline 构造 | `AggregatorNode._pre_rank_features`（`ma60_bias` 主键 + 缺失回退） |
| baseline 校验 | 197/197 个「全板块有 ma60_bias」日严格按 `ma60_bias` 降序 |

预注册 §2.1 的 581 日 / bull 324 / bear 257 是「缓存共同日期」计数；实际模型样本少 20 个早期熊市日（全部板块 <21 根），不改变 80/20 切分规则，仅使熊 dev/holdout 从 206/51 变为 190/47。该差异记录在 §7。

## 3. 因子确认（5 个外层折，purge=max(N)=20 日）

47/47 因子在每一折均满足 train 覆盖率 ≥80%；最小覆盖率为 fold 3 的 83.75%，其余折 ≥85.40%。每折 average linkage 均切出 **10 簇**。

| 折 | purge 后训练日 | 覆盖率最小 | 簇数 | 代表数 | 淘汰簇数 |
|---|---|---|---|---|---|
| 1 | 329 | 99.64% | 10 | 2 | 8 |
| 2 | 242 | 92.62% | 10 | 2 | 8 |
| 3 | 246 | 83.75% | 10 | 4 | 6 |
| 4 | 278 | 85.40% | 10 | 5 | 5 |
| 5 | 312 | 86.97% | 10 | 5 | 5 |

代表（覆盖率 / 牛 AUC / 熊 AUC / 所属簇）：

| 折 | 代表 | 覆盖 | bull AUC | bear AUC | 簇 |
|---|---|---|---|---|---|
| 1 | `c_pv_corr_20` | 100.0% | 0.5724 | 0.5352 | 3 |
| 1 | `d_adx14` | 99.95% | 0.5024 | 0.6060 | 10 |
| 2 | `c_pv_corr_20` | 100.0% | 0.5691 | 0.5080 | 4 |
| 2 | `d_adx14` | 97.18% | 0.5279 | 0.6284 | 10 |
| 3 | `c_pv_corr_20` | 100.0% | 0.5092 | 0.5737 | 4 |
| 3 | `c_mom10` | 100.0% | 0.5481 | 0.5715 | 5 |
| 3 | `b_launch_volume_expansion_5` | 100.0% | 0.5138 | 0.5255 | 6 |
| 3 | `d_adx14` | 97.15% | 0.5233 | 0.5018 | 10 |
| 4 | `b_ambush_accumulation_score` | 100.0% | 0.5864 | 0.5191 | 2 |
| 4 | `c_pv_corr_20` | 100.0% | 0.5091 | 0.5414 | 4 |
| 4 | `c_mom10` | 100.0% | 0.5312 | 0.5007 | 6 |
| 4 | `b_ambush_probe_score` | 100.0% | 0.6423 | 0.5847 | 9 |
| 4 | `d_adx14` | 97.44% | 0.5123 | 0.5588 | 10 |
| 5 | `b_ambush_accumulation_score` | 100.0% | 0.5771 | 0.5017 | 2 |
| 5 | `c_pv_corr_20` | 100.0% | 0.5124 | 0.5621 | 3 |
| 5 | `c_mom10` | 100.0% | 0.5270 | 0.5223 | 7 |
| 5 | `b_ambush_probe_score` | 100.0% | 0.6274 | 0.6047 | 8 |
| 5 | `d_adx14` | 97.72% | 0.5199 | 0.5188 | 10 |

符号稳定（pooled quiet8 AUC>0.5 至少 4/5 折）的 13 个因子：

```
b_ambush_accumulation_score, b_ambush_probe_score, b_launch_volume_expansion_5,
b_ma_order, b_turnover_expansion, breadth_thrust_10, c_ma20_bias, c_mom10,
c_mom60, c_new_high_count_20, c_obv_slope_20, c_pv_corr_20, d_adx14
```

每折 5–8 个簇「无符号稳定成员」被整簇淘汰（`no_sign_stable_member`），因此代表数远少于 10。完整 cluster map / 成员表 / 47 因子覆盖率与 AUC 在 JSON `folds[*]`。

## 4. 跨折稳定性（停止规则 1）

5 折代表集两两 Jaccard：

|  | 2 | 3 | 4 | 5 |
|---|---|---|---|---|
| 1 | 1.00 | 0.50 | 0.40 | 0.40 |
| 2 | — | 0.50 | 0.40 | 0.40 |
| 3 | — | — | 0.50 | 0.50 |
| 4 | — | — | — | 1.00 |

**中位数 = 0.500 < 0.60 → §8.1 触发，停止，不拟合最终模型。**

代表跨折出现次数：`c_pv_corr_20` 5/5、`d_adx14` 5/5、`c_mom10` 3/5、`b_ambush_accumulation_score` 2/5、`b_ambush_probe_score` 2/5、`b_launch_volume_expansion_5` 1/5。由于 §8.1 已先触发，未进入 §3.3 的「最终代表 ≥4/5 折出现」闸，也未做最终 80% 因子确认。

## 5. 权重、CV 与 holdout

| 阶段 | 状态 |
|---|---|
| 外层折 N/λ 内层选择 | 未执行（因子闸先停止） |
| 非负 logistic 拟合 | 未执行 |
| 最终 80% 因子确认 / 最终拟合 | 未执行 |
| holdout 评估 | **未执行、未读** |
| 模型卡 / `GOT_NODE2_WEIGHTED` | 未生成、未接线 |

按预注册 §3.3「不通过 → 停止，不拟合最终模型」与 §6.3「失败处置」，流程在因子确认后终止。没有可报告的 in-sample / CV / OOS 权重读数。

## 6. 判定对照

| # | 停止规则 | 状态 |
|---|---|---|
| 1 | 因子集跨折 Jaccard 中位数 <0.60 | **触发（0.500）** |
| 2 | 某代表未在 ≥4/5 折出现且无法替换 | 未进入（因子闸先停） |
| 3 | 内层 CV 的 N/λ 选择不稳定 | 未执行 |
| 4 | OOS 主判据 CI95 下界 ≤0 | 未读 |
| 5 | 牛/熊任一边显著为负 | 未读 |
| 6 | top5 alpha 显著为负 | 未读 |
| 7 | 任何步骤需要看 holdout 才能决定 | 未发生 |

## 7. 口径补充与偏离（实现层，均先于运行固定）

1. 因子取值 = 日截面 midrank 百分位（0–1）+ 经济方向翻转；缺失统一填 **0.5**（唯一能跨量纲聚合、且与 §4.1 缺失口径一致）。
2. 因子确认的单因子 AUC 用 **N=5** 的 `quiet8`（§0 的 T+5 历史审计主口径）。
3. 覆盖率 = 训练行中有值比例；AUC 只用有值行，避免 0.5 中性填充稀释。
4. 折内因子确认的 purge 用 **max(N 网格)=20**，保证任一候选 N 都不前视。
5. N/λ 稳定性（停止规则 3）操作化 = 外层 5 折所选 N 与 λ 的众数均 ≥3/5。
6. 「公式更简单」排序键 = 运算符/括号字符数，再按公式长度、因子名。
7. holdout 边界：最终训练集剔除标签窗口可能触达 holdout 的 dev 日（首个 holdout 日前 N 个交易日截断）。
8. in-sample 指标只在实际训练行上报，仅用于观察过拟合，不参与判定。
9. 模型样本 **561 日**（非 581）：前 20 个熊市日全部板块不足 21 根，Node 2 截面为空；因此熊 dev/holdout = 190/47。切分规则未变。
10. 因子闸（§3.3）在**任何权重拟合之前**判定；触发后不再执行外层折内层选参与拟合（预注册「不通过 → 停止，不拟合最终模型」）。
11. baseline 严格复用生产 `_pre_rank_features`：有 `ma60_bias` 的板块按原始值降序，缺失主键的板块由旧融合补足；197/197 个全 ma60 日与 `ma60_bias` 降序完全一致，排除了历史 24.62% probe 的「缺主键误回退」形态。
12. 代表淘汰后不尝试「替换成员」，直接整簇淘汰（§3.2 字面口径；停止规则 2 的「无法替换」未被触发）。

## 8. 产物

| 产物 | 路径 |
|---|---|
| 预注册 | `docs/got/plans/GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md` |
| 执行脚本 | `scripts/audit_node2_weighted_composite.py` |
| 读数 JSON | `data/_replay/node2_weighted_composite.json` |
| 测试 | `tests/test_node2_weighted_composite.py`（13 passed：47 因子契约、regime 计数、20% holdout/连续块、purge、Jaccard、聚类还原、代表淘汰、非负约束、梯度数值校验、regime 类别权重、baseline 主键/旧回退、因子因果性） |
| 模型卡 | 未生成（未过闸） |
| 生产开关 | 未新增 |

数据 hash（JSON `meta.data.sha256`）：board cache `1f7a0283…d9137`，index cache `a88e68cb…75284a`。

## 9. 后续

- 按 §6.3：记录 `stop`，不新增影子线、不切生产、不用 holdout 回调。
- 本结论只说明「47 因子 × 10 簇代表 × 非负 logistic」这一冻结形态在因子稳定性闸失败；不宣称 Node 2 多因子信息耗尽。
- 若重启，必须新写预注册（新的因子确认/聚类口径），不得复用本次 holdout；本次 holdout 未被读取，可保留为未来独立评估集。
