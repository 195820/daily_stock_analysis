# GOT Node 2 策略 skill 因子批 2 实验结果（2026-11-29）

- 日期：2026-11-29
- 状态：**executed_exploratory**
- 预注册：`GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md`（结果落盘前冻结）
- 性质：offline / exploratory；零生产改动、不写 DB/归档、不开 shadow
- 上游：`GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md`（批 1：结构因子 0/11、0/3）

## 0. 一句话结论

除缠论外，其余 skill 中**只有趋势/量能/相对强度**可以落到板块日线 OHLCV；
本批提炼 6 个因子，结果：

> **单因子 0/6 过闸，预注册组合 0/3 过闸。**
> 最好的 `v_rs_mom5` 也只是 `c_reversal_5` 的**精确排名镜像**（|ρ|=1.00），不是新信息；
> `v_breakout_quality` 训练段只有 **2.2%** 行触发，实际近似“全 0 + 0.5 填充”。

## 1. Skill 可计算性盘点（实际 15 内置 + 3 custom = 18）

预注册写“17 个”，实际 `strategies/*.yaml` 15 个 + `strategies/custom/*.yaml` 3 个，
计数修正不影响因子选取与协议。

| 处理 | skill | 原因 |
|---|---|---|
| 本批使用 | `bull_trend` / `ma_golden_cross` / `volume_breakout` / `bottom_volume` | 均线、突破、量能可算 |
| 本批使用（相对强度） | `dragon_head` / `hot_theme` | 仅取“强于市场”的 mom5 部分 |
| 不适用 | `event_driven` / `expectation_repricing` | 新闻语义 |
| 不适用 | `growth_quality` | 财务基本面 |
| 不适用 | `emotion_cycle` | 需要涨停家数/连板高度，板块缓存无此字段 |
| 不适用 | `dde_low_screener` | DDE 大单净量，不在板块 OHLCV |
| 不适用 | `forum_hot_screener` | 舆情 |
| 不适用 | `sector_leader` | 个股龙头，非板块指数 |
| 不适用（部分） | `hot_theme` 热榜、`dragon_head` 连板 | 需个股级涨停数据 |
| 已完成 | `chan_theory` / `wave_theory` / `box_oscillation` / `one_yang_three_yin` / `shrink_pullback` | 批 1 |

## 2. 家族 C：6 个单因子（q<0.05 加严）

| 因子 | 覆盖 | 非零率 | train IC vs U5 | train prec30 | OOS prec30 | OOS Δ | CI95 下界 | BH q | max\|ρ\| 旧因子 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `v_golden_cross` | 1.000 | 0.370 | −0.0242 | 10.44% | 10.74% | −5.95pp | −10.24 | 0.999 | 0.28 `c_accel_5_20` |
| `v_ma_spread_mom5` | 0.991 | 1.000 | +0.0111 | 13.70% | 13.20% | −3.48pp | −8.56 | 0.999 | 0.66 `c_accel_5_20` |
| `v_breakout_quality` | 1.000 | **0.022** | −0.0148 | 9.80% | 14.74% | −1.94pp | −7.71 | 0.999 | 0.29 `b_launch_trigger` |
| `v_platform_compression` | 0.890 | 0.948 | +0.0116 | 10.42% | 9.58% | −7.10pp | −11.44 | 0.999 | 0.55 `b_bb_width_pct` |
| `v_bottom_volume` | 1.000 | 0.975 | −0.0016 | 10.12% | 11.74% | −4.94pp | −9.26 | 0.999 | 0.39 `b_launch_breadth_level` |
| `v_rs_mom5` | 1.000 | 1.000 | +0.0019 | 13.02% | 15.38% | −1.31pp | −5.01 | 0.999 | **1.00 `c_reversal_5`（ρ=−1.000）** |

三个直接成立的观察：

1. `v_rs_mom5` 与 `c_reversal_5` 日截面 Spearman = **−1.000**：
   截面去均值只是同日内平移，不改变排名；该因子在排名空间与“5 日反转”完全等价。
   所谓“板块龙头相对强度”在日频 top30 里没有独立信息。
2. `v_breakout_quality` 非零率 2.2%：放量突破（20 日新高 + 2× 量 + 强势收盘）在板块指数上极稀疏，
   大多数交易日全截面为 0 → rank 后 0.5 填充 → 实际接近按代码字典序取 top30。
3. 唯二训练 IC 为正的因子（`v_ma_spread_mom5` +0.011、`v_platform_compression` +0.012）
   OOS 分别为 −3.48pp / −7.10pp，方向反转。

## 3. 家族 D：预注册组合

入选（train-only）：`v_ma_spread_mom5`、`v_platform_compression`、`v_rs_mom5`
（`v_rs_mom5` 因 IC>0 被机械选入，预注册不允许事后剔除）。

| 组合 | 成员数 | OOS prec30 | Δ vs ma60 | CI95 | BH q | 过闸 |
|---|---:|---:|---:|---|---:|---|
| `strategy_composite` | 3 | 11.16% | −5.53pp | [−10.07, −1.12] | 0.996 | ✗ |
| `blend_ma_comp` | 3+ma60 | 15.11% | −1.57pp | [−4.32, +1.41] | 0.996 | ✗ |
| `blend_ma_all` | 6+ma60 | 15.29% | −1.39pp | [−3.95, +1.06] | 0.996 | ✗ |

对照：随机 precision@30 = 8.493%，ma60 OOS = 16.6834%（199 日复现校验通过）。

## 4. 诊断

1. **Skill 提示词大多不是新因子**：趋势类 skill（多头排列/金叉/发散/平台/放量突破）
   在 47 因子里都有近似对应（`b_ma_order`、`b_ma20_slope`、`c_accel_5_20`、`b_bb_width_pct`、
   `d_volume_price_score`）；本批新因子的 |ρ| 0.28–0.66 说明只是重排组合。
2. **真正“新”的是事件型因子，但事件型在 top30 协议下不可用**：
   突破/金叉是稀疏事件，日截面 rank 后信息量集中在少数触发日；
   跨 199 日看，触发日的优势不足以抵消非触发日按 0.5 填充的随机性。
3. **外加一次 OOS 复用**：这是同一 2026 OOS 的第 5 类观察，
   即使出现正 Δ 也只能算候选；本轮连正 Δ 都没有。

## 5. 结论

**成立**

1. 除缠论外可提取的纯价量因子已基本穷尽：本批 6 个 + 批 1 的 11 个，
   剩余 skill 均依赖个股/资金/舆情/财务数据。
2. 18 个 skill 来源的新因子在两轮实验中 **0/17 单因子、0/6 组合过闸**。
3. 失败模式一致：新信息要么是旧因子的排名重述（|ρ|→1），要么是稀疏事件，
   与 `precision@30` 的截面排序目标不匹配。

**不能成立**

1. 不能断言“这些 skill 无效”——它们面向个股交易决策，不是板块截面排序因子。
2. 不能把 `v_breakout_quality` 的 OOS 14.74% 当潜力：非零率 2.2%，不显著且 CI 跨 0。
3. 不能继续在同一 OOS 上换窗口/阈值再试。

## 6. 下一步

- 因子提取方向收口：skill 文本已榨干，继续加因子只会在同一 OOS 上累积多重比较。
- 回到 `GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md` §6 第一步：**canonical 因子宇宙去重**
  （47 vs 25 概念映射），再决定是否需要新数据源（DDE/涨停/舆情）而不是新公式。
- 若未来引入事件型因子，应改用**事件触发口径**（触发日样本、事件窗口收益），
  不要塞进日频 top30 截面排序。

## 7. 产物

- 预注册：`docs/got/plans/GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md`
- 脚本：`scripts/audit_node2_strategy_factors_batch2.py`
- JSON：`data/_replay/node2_strategy_factors_batch2.json`
- 本报告：`docs/got/plans/GOT_NODE2_STRATEGY_FACTORS_BATCH2_REPORT_20261129.md`

## 8. 验证记录

```text
py_compile scripts/audit_node2_strategy_factors_batch2.py          passed
ma60 OOS 16.6834% / 199 日 复现校验                                passed
split: train=356 fit=351 oos=199                                  passed
家族 C: 6 个单因子全报，0 过闸，BH q 全 0.999                      passed
家族 D: 3 个组合全报，0 过闸，BH q=0.996                           passed
重复运行 delta_pp 与首次一致（确定性）                              passed
JSON: coverage.nonzero_train / corr_max_abs_vs_47 字段齐全         passed
```
