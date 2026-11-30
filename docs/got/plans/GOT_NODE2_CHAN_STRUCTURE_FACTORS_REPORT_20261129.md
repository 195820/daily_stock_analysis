# GOT Node 2 缠论结构因子实验结果（2026-11-29）

- 日期：2026-11-29
- 状态：**executed_exploratory**
- 预注册：`GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md`（结果落盘前冻结）
- 性质：offline / exploratory；零生产改动、不写 DB/归档、不开 shadow、不改 `_pre_rank_features`
- 上游：`GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md`（72 因子 0/1023 过闸）
- 触发：用户要求先尝试“从项目内已有 skill 提取新因子”，而不是先做 72 因子去重

## 0. 一句话结论

从 `strategies/*.yaml`（缠论 / 波浪 / 箱体 / 一阳夹三阴 / 缩量回踩）可计算地提炼出 **11 个价格结构因子**
（分型/笔/中枢/背驰/三买/斐波回撤/形态），但：

> **单因子 0/11 过闸，预注册组合 0/3 过闸。**
> 最好的 `blend_ma_all` 仅 +0.17pp（CI95 [−1.22, +1.52]，BH q=1.0），不构成增量。

新因子与现有 47 因子的最大 |ρ| 只有 **0.56**，说明**结构信息确实是新的，但新信息没有转化为 top30 命中**。

## 1. 口径（与预注册一致）

| 项 | 值 |
|---|---|
| Target | `Y_high = U5 top30`，K=30 |
| train / fit / OOS | 356 / 351 / **199** 日 |
| ma60 OOS | **16.6834%**（复现校验通过） |
| 全样本随机 precision@30 | **8.493%**（555 日） |
| 缺失填充 | 0.5；日截面 rank pct 后按预注册方向翻转 |
| 多重比较 | 家族 A=11 单因子；家族 B=3 组合；均 BH |

实现：`scripts/audit_node2_chan_structure_factors.py`（分型确认滞后 1 根，笔 `confirmed=end+1`，无未来函数）。

因子覆盖率（训练段）：`z_yyy_score` / `z_shrink_pullback` 100%，笔/中枢类 83–97%，
`w_fib_retrace` 仅 **41.1%**（预注册阈值 0.50 之下，自动失去组合资格）。

## 2. 家族 A：11 个单因子

| 因子 | 方向 | train cov | train IC vs U5 | train prec30 | OOS prec30 | OOS Δ vs ma60 | CI95 下界 | BH q | max\|ρ\| 旧因子 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `z_pen_net_dir_20` | +1 | 0.966 | +0.0234 | 10.53% | 12.68% | −4.00pp | −8.49 | 1.000 | 0.15 `c_mom10` |
| `z_swing_slope_atr` | +1 | 0.932 | +0.0295 | 8.88% | 10.84% | −5.85pp | −8.53 | 1.000 | 0.45 `c_mom60` |
| `z_zs_pos` | +1 | 0.863 | −0.0108 | 11.06% | 15.61% | **−1.07pp** | −4.24 | 1.000 | 0.56 `b_rrg_ratio_20` |
| `z_zs_width` | −1 | 0.863 | −0.0218 | 8.66% | 12.01% | −4.67pp | −9.58 | 1.000 | 0.30 `c_atr14_pct` |
| `z_zs_break_up` | +1 | 0.863 | −0.0121 | 10.09% | 13.10% | −3.58pp | −6.97 | 1.000 | 0.36 `c_ma20_bias` |
| `z_third_buy` | +1 | 0.863 | −0.0042 | 9.77% | 10.67% | −6.01pp | −9.41 | 1.000 | 0.26 `c_new_high_count_20` |
| `z_div_bottom` | +1 | 0.840 | −0.0054 | 10.00% | 10.97% | −5.71pp | −11.17 | 1.000 | 0.09 `c_mom60` |
| `z_div_top` | −1 | 0.830 | +0.0038 | 11.00% | 13.47% | −3.22pp | −8.53 | 1.000 | 0.15 `c_mom60` |
| `w_fib_retrace` | +1 | **0.411** | −0.0069 | 7.85% | 9.55% | −7.14pp | −11.44 | 1.000 | 0.10 `c_ma5_bias` |
| `z_yyy_score` | +1 | 1.000 | −0.0085 | 11.27% | 13.69% | −3.00pp | −6.68 | 1.000 | 0.42 `c_reversal_5` |
| `z_shrink_pullback` | +1 | 1.000 | +0.0089 | 11.14% | 15.04% | −1.64pp | −5.80 | 1.000 | 0.55 `b_ma_order` |

观察：

- 只有 `z_zs_pos`（−1.07pp，CI 跨 0）和 `z_shrink_pullback`（−1.64pp，CI 跨 0）没有显著为负；
  两者分别与 `b_rrg_ratio_20`（0.56）、`b_ma_order`（0.55）高度相关，本质上是现有趋势因子的噪声版本。
- `z_swing_slope_atr` 训练 IC 最高（+0.0295），OOS 却低 5.85pp——结构趋势因子在 2026 段失效。
- 训练 IC 与 OOS precision 方向不一致（3 个正 IC 因子中 2 个 OOS 显著为负），说明该维度不稳定。

## 3. 家族 B：预注册组合

入选规则（train-only，预注册）：train coverage ≥0.50 且 train rank IC > 0 →
`z_pen_net_dir_20`、`z_swing_slope_atr`、`z_div_top`、`z_shrink_pullback`。

| 组合 | 成员数 | OOS prec30 | Δ vs ma60 | CI95 | BH q | 过闸 |
|---|---:|---:|---:|---|---:|---|
| `chan_composite` | 4 | 12.11% | −4.57pp | [−7.99, −1.46] | 0.998 | ✗ |
| `blend_ma_comp` | 4+ma60 | 15.66% | −1.02pp | [−2.56, +0.52] | 0.998 | ✗ |
| `blend_ma_all` | 11+ma60（无 IC 选择） | 16.85% | **+0.17pp** | [−1.22, +1.52] | 0.998 | ✗ |

`blend_ma_all` 是唯一正 Δ，但 +0.17pp 远在噪声内；且它依赖“不筛选直接混 11 个”的事后观察，
按预注册不能作为通过证据（q=1.0，CI 下界 −1.22）。

## 4. 诊断

1. **结构信息是新的，但不是 alpha**：11 个因子与 47 个旧因子最大 |ρ|=0.56，
   没有“换皮”问题；但 OOS precision 全部落在 9.55%–15.61%，仅跑赢 8.49% 随机线，
   距离 ma60 的 16.68% 有系统性差距。
2. **top30 是极端截断**：结构因子描述的是“形态是否成立”，
   而 Y_high 需要的是“未来 5 日截面最强 30 个”，两者不是同一件事；
   形态成立 ≠ 相对强度领先。
3. **训练段 IC 与 OOS 命中错配再现**：与统一 72 的 `high52_prox` 问题同型——
   IC 度量全截面单调性，precision@30 只看尾部。
4. **简化缠论的实现边界**：未做 K 线包含处理、线段递归、多级别联立；
   `w_fib_retrace` 覆盖率 41% 也说明“回调到黄金位”在板块指数上并不常见。
   本轮结论只覆盖“简化可计算版”，不等于完整缠论无效。

## 5. 结论与下一步

**成立的结论**

1. 11 个结构因子可用、可复现、无未来函数；实现与数据口径已固化。
2. 在冻结 `Y_high` 199 日 OOS 上，**没有任何单因子或预注册组合超过 ma60**。
3. 结构因子与现有 47 因子的共线度低（≤0.56），失败原因不是重复，而是信号与 top30 目标不匹配。

**不能成立的结论**

1. 不能据此断言“缠论无效”——只验证了 11 个简化代理。
2. 不能把 `blend_ma_all` 的 +0.17pp 当作增量（CI 跨 0，q=1.0）。
3. 不能在同一 OOS 上继续调笔参数/中枢窗口/入选阈值来“救”这组因子。

**下一步（按预注册停止线）**

- 本方向到此为止，不切生产、不进 shadow。
- 回到 `GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md` §6 的第一优先项：
  **canonical 因子宇宙去重**（47 vs 25 的概念映射），而不是继续加因子。
- 若未来还要验证结构类信号，必须换**新鲜 OOS / walk-forward**，
  且预注册“结构信号 + 相对强度”的组合方式（例如仅作为 ma60 的条件过滤器）。

## 6. 产物

- 预注册：`docs/got/plans/GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md`
- 脚本：`scripts/audit_node2_chan_structure_factors.py`
- JSON：`data/_replay/node2_chan_structure_factors.json`
- 本报告：`docs/got/plans/GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md`

## 7. 验证记录

```text
py_compile scripts/audit_node2_chan_structure_factors.py            passed
ma60 OOS 16.6834% / 199 日 复现校验                                  passed
split: train=356 fit=351 oos=199                                    passed
家族 A: 11 个单因子全报，0 过闸，BH q 全 1.0                         passed
家族 B: 3 个组合全报，0 过闸，BH q=0.998                             passed
JSON: meta/ma60/factors/composites/eligible 字段齐全                 passed
```
