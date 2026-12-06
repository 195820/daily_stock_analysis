# GOT Node 2 B 残余单因子探针报告（2026-11-17）

> 性质：**只读离线探针，第二轮**。预注册
> [`GOT_NODE2_B_RESIDUAL_PREREGISTRATION_20261117.md`](GOT_NODE2_B_RESIDUAL_PREREGISTRATION_20261117.md)
> 先于运行冻结；独立 BH 家族 m=11，不复用第一轮 41 因子 q。产物
> `data/_replay/node2_b_residual.json`（`/data/` 忽略）。前置第一轮报告
> [`GOT_NODE2_FACTOR_CEILING_REPORT_20261117.md`](GOT_NODE2_FACTOR_CEILING_REPORT_20261117.md)：
> 五族 41 因子 0/41 过闸，B 仅覆盖 11/约 30。

## 0. 结论

**0/11 通过主闸门，且 11 个残余因子的 OOS 配对差全部为负。** launch 6 维软分/硬 trigger、
ambush 4 维完整复合/低位/accumulation/probe、FAST 3 日涨幅在本样本中没有一个能抬召回。

- 最好的残余因子是 `b_fast_3d_change`：OOS 配对差 **−0.3pp**（CI [−4.2, +3.3]），
  绝对召回 16.4%，仍未超过基线 16.6%。
- 最差的是 `b_ambush_low_position_60`：**−11.4pp**（CI [−17.1, −5.5]），
  绝对召回 5.6%；越低位置越优的埋伏假设在本样本反向。
- `b_ambush_composite_4d` **−8.3pp**（CI [−14.3, −2.3]），绝对召回 8.3%；
  `b_launch_composite_score` **−7.1pp**（[−12.7, −1.8]），绝对召回 9.6%；
  `b_launch_trigger` **−8.0pp**（[−13.7, −2.4]），绝对召回 8.7%。
- 0 个配对差为正、0 个 CI95 下界 >0、0 个 q<0.10；所有 q=1.000。
- `b_ambush_probe_score`/`b_launch_trigger`/`b_ambush_accumulation_score` 的 OOS IC
  为正（+0.058/+0.052/+0.049），但召回与 top5 超额均为负——IC 没有转化为召回或选中集收益。

**判定**：B 残余**可测部分**全 null；结合第一轮 A/C/D/E 全 null + B 代表子集 null，
node2 自有信息在**可测单因子/单复合**范围内已无可用排序键。相位/年龄因缓存无跨日
相位链**未测**，登记为未测项，不写成 null。按计划 §6b 触发风险登记：**成分股回补裁决
或 80% 前提重谈**；不调 K、不改权重/符号、不启动第②级、不进 shadow/生产。

## 1. 口径

与第一轮完全一致：

| 项 | 设定 |
|---|---|
| 数据 | 358 板 × 581 日；train 58 / OOS 516；合计 574 日 |
| 主 population | T+5 绝对 ≥8% 且窗口内无单日 ≥4% 暴涨（quiet8） |
| 容量 | 232 日（OOS 207 / train 25）；`1≤|P|≤30` |
| 排序 | 原始值 → average-rank 截面百分位 → 方向调整 → top30 |
| 主比较 | 逐日配对差 vs 同日生产 `_pre_rank_features`（K=30） |
| 主闸门 | OOS 配对差 block CI95 下界 >0 **且** 本轮 11 项 BH-FDR q<0.10 |
| 辅助 | 日 rank IC、top5 超额；仅描述 |
| 基线 | all 15.8% [11.8,20.1]；train 8.4%；OOS 16.6% [12.4,21.2] |

## 2. 主读数（OOS）

| 因子 | 绝对召回 | Δ vs 基线 | 配对差 CI95 | q | 过闸 |
|---|---:|---:|---|---:|:---:|
| `b_fast_3d_change` | 16.4% | −0.3pp | [−4.2, +3.3] | 1.000 | n |
| `b_launch_volume_expansion_5` | 14.9% | −1.7pp | [−8.1, +4.7] | 1.000 | n |
| `b_launch_breadth_level` | 12.9% | −3.7pp | [−8.3, +0.7] | 1.000 | n |
| `b_ambush_probe_score` | 10.6% | −6.0pp | [−11.4, −0.8] | 1.000 | n |
| `b_launch_price_position_20` | 10.1% | −6.5pp | [−10.8, −2.6] | 1.000 | n |
| `b_launch_composite_score` | 9.6% | −7.1pp | [−12.7, −1.8] | 1.000 | n |
| `b_launch_trigger` | 8.7% | −8.0pp | [−13.7, −2.4] | 1.000 | n |
| `b_launch_volume_ratio` | 8.5% | −8.2pp | [−13.7, −3.0] | 1.000 | n |
| `b_ambush_composite_4d` | 8.3% | −8.3pp | [−14.3, −2.3] | 1.000 | n |
| `b_ambush_accumulation_score` | 6.5% | −10.1pp | [−15.3, −4.9] | 1.000 | n |
| `b_ambush_low_position_60` | 5.6% | −11.4pp | [−17.1, −5.5] | 1.000 | n |

计数：正配对差 **0/11**；CI95 下界 >0 **0/11**；q<0.10 **0/11**；全部 q=1.000。
最高绝对召回 16.4%，低于基线 16.6%，距 80% 差 63.6pp。

### 2.1 分窗（关键复合）

| 因子 | 窗口 | 召回 | Δ | CI95 | 配对日 |
|---|---|---:|---:|---|---:|
| `b_launch_composite_score` | all | 9.5% | −6.4pp | [−11.4, −1.8] | 230 |
|  | train | 8.2% | −0.3pp | [−8.1, +7.7] | 25 |
|  | OOS | 9.6% | −7.1pp | [−12.7, −1.8] | 205 |
| `b_ambush_composite_4d` | all | 8.0% | −7.8pp | [−13.1, −2.5] | 232 |
|  | train | 4.7% | −3.8pp | [−13.3, +4.2] | 25 |
|  | OOS | 8.3% | −8.3pp | [−14.3, −2.3] | 207 |
| `b_ambush_low_position_60` | all | 7.0% | −9.0pp | [−15.3, −2.9] | 228 |
|  | train | 18.3% | +9.9pp | [−12.5, +38.8] | 25 |
|  | OOS | 5.6% | −11.4pp | [−17.1, −5.5] | 203 |
| `b_fast_3d_change` | all | 17.5% | +1.7pp | [−2.4, +6.0] | 232 |
|  | train | 26.6% | +18.2pp | [−2.5, +36.2] | 25 |
|  | OOS | 16.4% | −0.3pp | [−4.2, +3.3] | 207 |

低位置在 train 名义正、OOS 强负，方向不稳定；不是可用候选。

## 3. 辅助读数

### 3.1 rank IC（OOS，方向调整）

| 因子 | IC | CI95 |
|---|---:|---|
| `b_ambush_probe_score` | +0.058 | [+0.025, +0.092] |
| `b_launch_trigger` | +0.052 | [+0.016, +0.089] |
| `b_ambush_accumulation_score` | +0.049 | [+0.021, +0.076] |
| `b_launch_price_position_20` | +0.036 | [−0.001, +0.075] |
| `b_fast_3d_change` | +0.003 | [−0.032, +0.040] |

三个 IC 显著为正的因子，绝对召回只有 10.6%/8.7%/6.5%，top5 超额分别为
+0.014%/−0.159%/−0.369%——**IC 与召回/选中集收益脱钩**，不能作为排序键。

### 3.2 top5 选中集超额（OOS）

| 因子 | 超额 | CI95 |
|---|---:|---|
| `b_ambush_probe_score` | +0.01% | [−0.21, +0.24] |
| `b_launch_trigger` | −0.16% | [−0.42, +0.10] |
| `b_ambush_low_position_60` | −0.23% | [−0.61, +0.19] |
| `b_launch_composite_score` | −0.32% | [−0.62, −0.02] |
| `b_ambush_composite_4d` | −0.38% | [−0.62, −0.13] |
| `b_ambush_accumulation_score` | −0.37% | [−0.64, −0.08] |

没有一档显著为正；复合/accumulation 的 top5 显著为负。

## 4. 合并判定与风险登记

第一轮 + 第二轮合计：

| 集合 | 结果 |
|---|---|
| A 宽度动态 8 | 全 null（最大 +0.75pp） |
| B 代表子集 11 | 全 null（最高绝对召回 21.6%，q≥0.277） |
| B 残余可测 11 | **全 null，且 0 个正配对差** |
| C 经典价量 12 | 全 null（名义 `c_ma60` +8.3pp，q=0.277） |
| D 库函数 4 | 全 null（IC 最高 +0.045，召回负） |
| E 截面结构 6 | 全 null（最大 +5.0pp，q=0.320） |
| 相位/年龄 | **未测**（无跨日相位链，不伪造代理） |

**结论**：两轮预注册合计 **52 个可测单因子/单复合全 null**；相位/年龄不可测，未算 null。
这不是「所有 node2 信息都无效」的数学断言，而是本计划 §6b 的可执行风险登记条件：
下一步应裁决 **成分股细粒度回补**（D 层，365 股×5 个月无 OOS 深度，是独立数据工程）
或 **80% 前提重谈**；不跨 node3/node4，不把召回责任搬进 node6，不调 K/不改权重/不改符号。

仍未闭环的独立项：完整 6 维 v2 + 蓄水池侧门探针（需要跨日相位/RRG 轨迹，独立预注册）；
本报告的 4 维 composite 不是 6 维 v2，不能替代侧门健康度结论。

## 5. 产物与复现

- 预注册：`docs/got/plans/GOT_NODE2_B_RESIDUAL_PREREGISTRATION_20261117.md`
- 脚本：`scripts/audit_node2_b_residual.py`
- 读数：`data/_replay/node2_b_residual.json`（`/data/` 忽略）
- 单测：`tests/test_node2_b_residual.py`（生产 accumulation 对拍/trigger 合成突破/
  4D 复合+probe/无前视/注册表，5 passed）
- 全量耗时：约 **100s**（358 板因子序列 + 574 日扫描 + 11×3 组 block bootstrap）
- 复现：
  ```bash
  python scripts/audit_node2_b_residual.py \
      --json data/_replay/node2_b_residual.json
  ```
- 运行锚点：预注册/脚本提交 `5156a60`；运行后回填本报告，未改生产代码。
