# Node 2 加权多因子复合 V3 预注册（2026-11-26）

> 状态：**已执行（2026-11-26）：稳定性闸通过（4 簇均 20/20），但 holdout 主判据 CI95 下界 −0.2705 ≤0、bull 显著为负（−25.05pp）→ stop；未切生产（exploratory）**。
> 执行报告见 [`GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`](GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md)。
> 以下为执行前的冻结原文，口径与判据未改动。
>
> 性质：Node 2 **孔径召回**研究（exploratory 第三次假设），不是 Node 6 alpha 研究，
> 不是生产切换记录。约束同 V1/V2：不跑 v2 GOT、不新增 LLM、不补 A6、只读缓存。
>
> 前序：V1 stop @ 精确 key Jaccard 0.500；V2 stop @ launch/accel 簇代表率 10/20
> （content Jaccard 0.8409 通过、精确 key Jaccard 0.4722、匹配簇 Jaccard 1.0）。

---

## 0. 假设

V2 把失败定位到一个具体簇，而不是整个因子集：

- 簇 2（埋伏吸筹）、6（动量/价量，23 成员）、8（ambush probe）、9（launch trigger）
  内容与簇代表率均稳定（20/20）；
- 簇 7（launch/accel，7 成员）簇代表率仅 10/20，代表 `d_volume_price_score` 牛市 IC 0.0187；
- 簇 6 的代表 key 频率仅 9/20，但簇代表率 20/20 —— 纯 tie-break 伪影。

**V3 假设**：簇 6 与簇 7 同属 launch/动量族（V2 跨簇平均相关 0.228，高于全局非对角
均值 0.141）。把二者合并为一个簇（9 簇），可让 launch/accel 成员借簇 6 的稳定成员
获得代表资格；若合并后的代表仍不能通过稳定性闸，则放弃该族。

这是**定向合并假设**，不是重新搜索因子：除簇 6+7 外，其余簇与成员不变。

## 1. 数据与标签（沿用 V1/V2）

- 板块缓存 `board_ohlcv_cache.json`（358 板、581 共同日）；指数缓存 `index_ohlcv_cache.json`。
- 标签 T+1 开盘 → T+N 收盘；主标签 `quiet8`；副标签 `abs8`。
- 筛选标签：N=5 连续前向收益（仅用于代表 IC）。
- 模型样本 561 日：bull 324 / bear 237；dev 259/190，holdout 65/47。
- 确认集 = dev 中「N=5 标签窗口不触达 holdout」的日期，**379 日**（与 V2 相同）。

## 2. Regime（沿用 V1/V2）

- `000300.SH` close > MA60 → bull，否则 bear；只用于分层/评估，不作 Node 2 特征。

## 3. 冻结的合并成员（来自 V2 dev 分区，2026-11-26）

**簇 6（23）**：

```
b_ad_confirm, b_ad_slope_20, b_high20_dist, b_launch_composite_score,
b_launch_price_position_20, b_launch_volume_expansion_5, b_ma20_slope,
b_ma_order, b_rrg_ratio_20, b_turnover_expansion, breadth_ad_slope_20,
breadth_balance_20, breadth_persistence_20, c_ma10_bias, c_ma20_bias,
c_ma60_bias, c_mom10, c_mom60, c_new_high_count_20, c_obv_slope_20,
d_bollinger_score, d_macd_score, e_market_rs_20
```

**簇 7（7）**：

```
b_fast_3d_change, b_launch_volume_ratio, b_rrg_momentum_5,
breadth_thrust_10, c_accel_5_20, c_ma5_bias, d_volume_price_score
```

合并后簇 6+7 = 30 个成员；总簇数 9。

## 4. 因子确认（V3）

1. 在确认集上重算 47 因子截面（V1 `build_dataset`）、覆盖率 ≥80%、signed Spearman
   平均相关、average linkage 切 10 簇（沿用 V1/V2 参数）。
2. **分区漂移检查**：重算的簇 6/7 成员集必须与 §3 完全一致；不一致 → `stop`（不合并、
   不跑后续）。
3. 合并簇 6+7；其余簇不变。
4. 每簇代表：覆盖率优先；pooled、bull、bear 的 N=5 rank IC 均 >0；同分按公式简单度/
   长度/因子名。
5. 无合格成员的簇整簇淘汰（包括合并簇）。

## 5. 稳定性闸（V3）

- **固定 V3 分区**（合并后 9 簇，不再逐次重聚类；V2 已证簇结构稳定：content 0.8409、
  匹配簇 Jaccard 1.0）。这是 V3 与 V2 的唯一稳定性口径差异。
- dev 内按 regime 分层 moving-block bootstrap：块长 20、B=20、seed 42。
- 每次重采样只重算 IC/覆盖率并在固定分区内选代表；读数：
  - `cluster_representation`（**主门**）：每个全 dev 代表所在簇在 ≥16/20 次重采样中
    仍产出代表；
  - 诊断（不设门）：精确代表 key 的 `rep_frequency`、代表集 `rep_jaccard_median`。
- 门限：每个代表所在簇 `cluster_representation ≥ 16/20`。
- 不通过 → 停止，不拟合最终模型。

## 6. 权重、CV、holdout、判定（沿用 V1/V2，冻结）

- 非负 logistic（L2 只罚权重，不罚截距）；缺失填 0.5；`λ∈{0.01,0.1,1,10}`、
  `N∈{5,10,20}`；内层 CV 按 `recall@30` 选 N/λ，log loss tie-break。
- 外层 5 折（牛/熊各 5 块，验证块前后 purge N 日）；固定 V3 代表，不逐折重选。
- holdout：牛/熊各最近 20%；最终模型在 80% 上选 N/λ、重拟合（边界 purge），
  holdout **只读一次**。
- 主判据：holdout `quiet8` recall@30 同日配对差 block bootstrap（块长=N、2000、seed 42）
  CI95 下界 >0；guardrail 同 V1（牛/熊、top5 alpha）；`abs8` 只报告。
- N/λ 稳定性：外层 5 折众数均 ≥3/5。

## 7. 探索性与生产形态

- 本轮为 V1/V2 后的第三次假设，holdout 虽 study-local 未读，但期间与既有研究重叠；
  结论一律标注 **exploratory**。
- **不自动切生产**：不新增 `GOT_NODE2_WEIGHTED`、不改 `_pre_rank_features`、不写生产
  模型卡；是否进入生产由用户单独裁决。
- 若未来切生产，须重新预注册开关/回滚/监控。

## 8. 停止规则

任一成立即停止，不得继续调参：

1. 分区漂移检查失败（簇 6/7 成员与 §3 不一致）；
2. 稳定性闸：任一代表所在簇 `cluster_representation < 16/20`；
3. 内层 CV 的 N/λ 选择不稳定（外层众数 <3/5）；
4. OOS 主判据 CI95 下界 ≤0；
5. 牛/熊任一边显著为负；
6. top5 alpha 显著为负；
7. 任何步骤需要看 holdout 才能决定。

## 9. 产物

- 合并后的 cluster map、代表表、覆盖率、IC、稳定性读数；
- 每折 N/λ、权重、in-sample/CV 指标；
- 逐日 recall、配对差、block CI、regime 分层、`abs8`；
- 测试（合并、漂移检查、固定分区稳定性）；
- 执行报告 + CHANGELOG + README 索引；不生成生产模型卡。

## 10. 明确不做

- 不跑 v2 GOT；不新增 LLM；不补 A6；
- 不把市场/regime 作为 Node 2 特征；
- 不搜新因子、不翻符号、不调 K、不回调既有阈值；
- 不合并除 6+7 以外的簇、不在看到 holdout 后改合并/阈值；
- 不用 holdout 做任何迭代选择；不切生产。
