# GOT Node 2 canonical 监督层评估预注册（2026-11-29）

- 状态：**executed_negative_diagnostic**（结果见 `GOT_NODE2_CANONICAL_SUPERVISED_REPORT_20261129.md`）
- 性质：offline / train-fit / 预测优先；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：`GOT_NODE2_CANONICAL_DEDUP_REPORT_20261129.md`（71 组结构，train-only）
- 目的：在 71 组 canonical 分数上拟合 `Y_high`，最大化每日 **precision@30（=recall@30）**

## 0. 定位

Node 2 只做预测排序，不做解释。解释归 Node 6。
去重/聚簇的作用是**控制共线与重复计权**，不是讲经济故事；71 组是特征基。

本预注册只回答一个问题：

> 在冻结的 71 组 canonical 分数上，一个标准监督模型能否比
> ma60 与 71 组等权 baseline 拿到更高的 precision@30？

不做：2^71 子集搜索、结构重调、语义合并、GBDT/树模型、Node 6 解释、生产切换。

## 1. 冻结输入

| 项 | 值 |
|---|---|
| 结构 | `data/_replay/node2_canonical_dedup.json` 的 71 组；**评估期间不再改** |
| 特征 | 71 维组分数 `s_c(i,t)`（S4.3 极性核心成员 rank 等权均值） |
| 目标 | `Y_high` = 每日 U5 top30（`U5=(r_{t+1→t+5}-000905)/vol20/√5`） |
| K | 30 |
| train | 2024-07-17 ～ 2025-12-31；最终拟合用 `train_days[:-5]`（标签到期） |
| 2026 | 2026-01-05 ～ 2026-11-02；**diagnostic_only** |
| 确认窗口 | 2026-11-09 之后 ≥60 交易日，或未参与选择的 walk-forward |

组分数缺失规则（与结构文档一致）：

```text
s_c(i,t)=mean_{f∈core(c)} rank_pct_f(i,t)
可用成员 < ceil(|core|/2) → s_c=NaN
当日可用组 < 80% → 该日不排名
```

模型输入：组分数缺失填 **0.5**（中性）；当日可用组 <80% 的样本不参与拟合/评估。

## 2. 模型（唯一 primary）

```text
S(i,t) = Σ_{c=1..71} w_c * s_c(i,t) + b
```

- **有符号** L2 logistic（不设 `w_c≥0`）：目标是预测，不要求单调/可解释；
- class-balanced（正例总权重 0.5 / 负例 0.5）；
- λ 网格 `{0.01, 0.1, 1.0, 10.0}`；
- 4 折 **按日 purged** CV，折边界 embargo 5 日（标签前视 5 日）；
- CV 指标：验证日逐日 precision@30 的均值；并列取**较大 λ**；
- 最终权重只在 `train_days[:-5]` 拟合；
- 不选特征、不做 forward、不做子集；71 个权重一次拟合。

**为什么不用非负**：非负是旧的可解释/单调约束；本轮目标是纯预测，放弃它。
如果 CV 显示过拟合，只允许在**同一预注册**内报告，不得临时换 GBDT 再挑结果。

## 3. 基线

1. `c_ma60_bias` 单因子 top30；
2. 71 组等权 `mean_c s_c` top30；
3. （诊断）47 旧因子等权？不做，避免新增家族。

两条基线均为描述性，不参与“选模型”。

## 4. 评估与闸门

- 每日 `precision@30 = |top30 ∩ Y_t|/30`；因 `|Y_t|=30`，它同时是 recall@30。
- 报告：CV / train / 2026 diagnostic / 分年、分 regime（描述性）。
- 闸门（确认性，仅 fresh window 可用）：
  1. fresh Δ vs ma60 > 0；
  2. 配对 block bootstrap（块长 5、2000 次、seed 42）CI95 下界 > 0；
  3. 单侧 `p_gt0 < 0.05`。
- CV 闸门（拟合阶段，非确认）：
  1. CV precision > ma60 CV；
  2. CV precision > 71 组等权 CV。
  两条都不过 → 停止，不做特征搜索/换模型。
- 2026 diagnostic 只用于报告，不参与 λ、特征或模型选择；不得称为“确认”。

## 5. 泄漏控制

- 结构（S1–S4）只在 train 上拟合；2026 不参与。
- CV 使用**冻结结构**（不是每折重聚类）：存在轻微乐观偏差（结构见过全部 train 日），
  在报告中明确；确认性结论只来自 fresh window。
- 最终模型在 `train_days[:-5]` 拟合后**冻结**（权重、λ、特征定义），
  fresh window 到达前不再改。
- 目标字段只在评估脚本读取；结构脚本继续保持零目标。

## 6. 家族与多重比较

- 1 个 primary（有符号 L2 logistic）；
- 2 个基线（描述性，不择优）；
- 无 BH；无子集；无特征搜索。
- 如果 primary 失败，下一轮可以预注册 GBDT/排序损失，但不能在同一轮里换模型重挑。

## 7. 停止规则

1. CV 未同时超过两条 baseline → `stop_no_supervised_increment`；
2. fresh window 未到 → 状态只能是 `unconfirmed`；
3. fresh 闸门不过 → 记录负结果，不改结构/模型重跑；
4. 任何“在 2026 上调 λ/特征/模型”的行为都视为无效。

## 8. 产物

- 脚本：`scripts/audit_node2_canonical_supervised.py`
- JSON：`data/_replay/node2_canonical_supervised.json`
- 报告：`GOT_NODE2_CANONICAL_SUPERVISED_REPORT_*.md`

JSON 至少包含：

```text
meta: status, structure_sha256, dataset_sha256, train/oos windows,
      n_groups=71, lambda, cv_folds, embargo_days, model="signed_l2_logistic"
cv: per-fold precision, mean, lambda_grid
weights: {group: w}, intercept, nonzero_count, max_abs_w
baseline: ma60, equal_weight_71
eval: train/oos precision, delta vs ma60/equal, ci95, p_gt0
summary: decision
```

## 9. 限制（预先登记）

1. 71 组是 τ=0.90 的定义值；τ=0.85/0.95 给出 68/77，不保证 71 是“真实维数”。
2. 线性 logistic 只测线性可加；不做交互/非线性。
3. 71 维对 351 个有效交易日不算小样本，但 CV 的结构乐观偏差仍在。
4. 2026 已被多轮研究看过，只能作 diagnostic。
5. 不含 S/T、成本、Node 6；不构成生产建议。
6. `cmf20`、`v_rs_mom5` 目前由审计脚本计算；接入生产前必须落到生产因子代码。
