# GOT Node 2 去重 77 单元 + 事件因子表示消融预注册（2026-11-30）

- 性质：offline exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档。
- 目的：验证两件事，分开归因：
  1. 去掉 3 组近重复/完全反向列（80 → 77）是否损伤召回；
  2. 6 个稀疏事件因子改成 `trigger 二值 + 触发内强度 rank`（80 → 86）是否提升召回。

## 固定协议

- 面板：89 候选 → canonical dedup S3 的 80 单元；
- 标签：`Y_high = U5` 每日 top30；U5 定义不变；
- 训练 2024-07-17～2025-12-31，4 折扩张窗口 OOF，embargo 5 日，最终重训；
- OOS 2026-01-05～2026-11-02；
- 公共有效行：80 单元的覆盖率 ≥0.8（198,228 行），所有变体使用同一行集；
- 模型：`HistGradientBoostingClassifier(max_depth=3, lr=0.05, max_iter=200,
  l2_regularization=1.0, max_features=1.0, early_stopping=False, random_state=42)`；
- 类别平衡权重 `w1=0.5n/n+`、`w0=0.5n/n-`；
- 推理/评估：每日 Top-K=100/150，不用固定 τ。

## 变体

| 变体 | 特征数 | 改动 |
|---|---:|---|
| `base80` | 80 | 现行基线：midrank + fillna(0.5) |
| `dedup77` | 77 | 去掉 `c_reversal_5`、`vwap_dev20`、`breadth_price_divergence_5` |
| `event86` | 86 | 6 个事件因子各拆成 `trigger + intensity`（替换原 6 列） |
| `both83` | 83 | 同时做 `dedup77` 与 `event86` |

### 去重选择

| 被去掉 | 保留 | 依据 |
|---|---|---|
| `c_reversal_5` | `v_rs_mom5` | 日截面 rank 相关 **−1.0000**，完全反向；保留正向动量 |
| `vwap_dev20` | `c_ma20_bias` | 相关 **+0.9895**；保留更简单的 MA20 乖离 |
| `breadth_price_divergence_5` | `breadth_ratio_mom_5` | 相关 **+0.9864**；保留更简单的宽度变化 |

### 事件因子表示

因子：`z_zs_break_up`、`z_third_buy`、`z_div_bottom`、`z_div_top`、
`v_golden_cross`、`v_bottom_volume`。

- `trigger = 1 if raw > 0 and finite else 0`；
- `intensity`：仅对该日 `trigger=1` 的板块，按 `raw × direction` 做 midrank 到 [0,1]；
  未触发/缺失为 `NaN`，不填 0.5，交给 HGB 的缺失分桶；
- 方向：`z_div_top=-1`，其余 5 个 `+1`；
- 每因子 2 列：`<name>_trigger` 与 `<name>_intensity`；
- 原 6 列 midrank 删除，不保留，避免同一信息重复。

## 假设

**主假设**：

- **H1（简化安全）**：`dedup77` 相对 `base80` 的 K=100 与 K=150 召回下降均 ≤0.5pp；
  若成立，去重可作为清洁动作采纳。
- **H2（事件表示）**：`event86` 相对 `base80` K=100 提升 **≥1pp**，且 K=150 不下降；
  同时 ≥60% 的 OOS 月份方向为正。
- **H3（合并）**：`both83` 相对 `base80` K=100 提升 **≥1pp**；
  且 `both83` 相对 `event86` 下降 ≤0.5pp（去重不抵消事件收益）。

**次要**：`event86` 相对 `dedup77` 的增益用于确认事件表示是否独立于去重。

## 指标与判定

- 主指标：OOS 每日 top30 recall@K=100 等权均值；K=150 次之；
- OOF 指标仅上下文，不用于挑变体；
- 不确定性：相对 `base80` 的每日召回差，按 5 日块 block bootstrap（2000 次，seed=42），
  报告 90% CI；
- 月度：2026 各月 K=100/150，统计正向月份比例；
- 决策：H1 成立 → 去重可作为简化；H2/H3 成立 → fresh-window（2026-11-09 后 ≥60 日）
  确认候选；不成立 → 拒绝；生产零改动。

## 备注

- `b_ambush_probe_score` 是纯二值（91.6% 众数、2 个唯一值），但不在本轮 6 个事件因子内；
  单独做移除消融，避免与 trigger/intensity 改动混在一起。
- `b_launch_composite_score` 的移除消融同样另立，不与本轮混合。
- 上一轮已证明全局 NaN 处理（不区分事件）无 ≥1pp 收益；本轮只改**有信息量的缺失模式**。
