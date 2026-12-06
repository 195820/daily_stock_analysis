# GOT Node 2 簇内去重 9 簇分数预注册（2026-11-28）

- 日期：2026-11-28
- 状态：**preregistered_not_run**
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_TRAINED_WEIGHT_UNION_REPORT_20261128.md`
  - `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`
  - `GOT_NODE2_TRAINED_WEIGHT_UNION_PREREGISTRATION_20261128.md`

## 0. 问题

上一版把 47 个因子一次性塞进非负 logistic，簇 6 有 15/21 个非零权重，
同簇 K30 平均重合 33%、最高 60%–78%，没有做簇内去重；OOS 也低于 ma60。

本实验只回答：

> 先在每个 V3 簇内做**去重**，每簇只保留一个代表因子，形成 **9 个簇分数**；
> 再在训练期学习 9 个非负权重，最终 K=30，是否能在 OOS 超过 ma60？

这不是：
- 不是 30 成员簇均值；
- 不是 47 维同时拟合；
- 不是逐个因子 forward；
- 不是 union 候选；
- 不是 OOS 调参。

## 1. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子 | `WEIGHTED_KEYS` 47；方向已调整；缺失 0.5 |
| 主 target | `u5_top30`（每日 U5 top30） |
| K | **30** |
| train | 2024-07-17～2025-12-31，356 日 |
| CV 可用段 | `train_days[:-5]`，351 日；CV 最后日 2025-12-24 |
| CV 标签末端 | 2025-12-31；以 `000905.SH` 指数日历为准，并与 valid-U5-day 交叉校验 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary net；不参与主闸门 |
| S/T | 不接入 |

## 2. 簇与去重

使用 V3 冻结的 9 个簇：

```text
簇1(2), 簇2(5), 簇3(1), 簇4(1), 簇5(5),
簇6(30), 簇8(1), 簇9(1), 簇10(1)
```

每簇只保留 **一个代表因子**：

1. 在该簇的成员因子中，计算训练段每日截面 Spearman rank IC：
   `corr(x_f, U5)`，取训练日均值；
2. 选择 mean IC 最高的成员；
3. 并列规则：
   - mean IC 差 < `1e-9` 时，覆盖率（训练段有限值比例）高者；
   - 仍并列，按因子 key 字典序升序；
4. 方向不翻转；若某簇所有成员 IC≤0，仍选最高者，权重模型可给 0；
5. 代表选择**只看训练段**：
   - CV 每折在 `tr_days` 内重选代表；
   - 最终代表只用 `train_days[:-5]`（351 日）；
   - OOS 不参与代表选择。

簇分数就是代表因子的 `x`，不再做簇均值、不再加同簇其它因子。

## 3. 模型：9 维非负 L2 logistic

### 3.1 分数

```text
S_i = Σ_{c=1..9} w_c * x_i,rep(c) + b
w_c >= 0
```

- 9 个特征，对应 9 个簇代表；
- `x` 是冻结的 midrank 百分位，方向已调整；
- 权重只用训练期标签学习；
- 不手工调权重。

### 3.2 训练

- 训练样本：训练段全部有效板块行（不是候选 union）；
- 正例：`y_set`（U5 top30）；
- 负例：其余；
- class-balanced：正例总权重 0.5，负例总权重 0.5；
- 非负 L2 logistic，L2 只罚权重，不罚截距；
- 使用现有 `fit_weighted_logistic`。

### 3.3 正则化 λ

- λ 网格：**{0.01, 0.1, 1.0, 10.0}**；
- 4 折 purged CV；每折在 `tr_days` 内重选 9 个代表；
- CV 指标：验证段逐日 top30 precision@30 的均值；
- 并列取**较大 λ**（更强正则）；
- 最终代表 + 最终权重只在 `train_days[:-5]` 拟合；
- OOS 不参与 λ/代表/权重选择。

## 4. 基线与评估

### 4.1 基线

1. **ma60**：`c_ma60_bias` 单因子 top30；
2. **9 簇代表等权**：`mean_c x_rep(c)` top30；
3. **9 维训练权重模型**：`x_rep @ w + b` top30。

- ma60 是生产 incumbent；
- 9 代表等权是去重后的简单 composite baseline；
- 训练权重模型是 primary。

### 4.2 主指标与闸门

- 每日 top30 与 `y_set` 的 precision@30；U5 下 precision=recall；
- 主比较：训练权重模型 vs ma60 的逐日配对差；
- `block_bootstrap_stats`：块长 5，2000 次，seed 42；
- 主闸门（全满足）：
  1. 模型 CV precision > ma60 CV precision（同折同验证日）；
  2. OOS Δ > 0；
  3. OOS CI95 下界 > 0；
  4. 单 primary 的 one-sided `p_gt0 < 0.05`。
- 本实验只有一个 primary；不做 BH-FDR；等权/描述性结果不参与闸门。
- 不因 OOS 结果回写 λ、代表、权重或簇结构。

### 4.3 Secondary

- 模型 vs 9 代表等权；
- full/train/OOS precision、top30 net（0.2% 成本）、rankIC；
- 9 个代表因子、簇、权重、非零数；
- 分年/regime 描述。

## 5. 判定与停止

- **无过闸**：
  - 记录“9 簇去重 + 训练权重无增量”；
  - 停止本阶梯；不追加第 10 个因子、不改代表规则、不换 λ、不在 OOS 上调权重。
- **过闸**：
  - 只记录为 `eligible_for_fresh_confirmation_not_production`；
  - 不切生产、不进 shadow、不改 `_pre_rank_features`；
  - 下一轮必须使用未参与本轮选择的新数据/前瞻窗口，另写确认性预注册。
- **等权 9 代表过闸**：只说明简单去重 composite 有效，不能算训练权重模型的功劳。

## 6. 产物

- 脚本：`scripts/audit_node2_cluster_dedup_9score.py`（本预注册后创建/执行）
- JSON：`data/_replay/node2_cluster_dedup_9score.json`
- 报告：`docs/got/plans/GOT_NODE2_CLUSTER_DEDUP_9SCORE_REPORT_20261128.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, factors_sha256, k, train/cv/oos windows,
      cv_label_end, calendar_source, lambda_grid, n_clusters,
      nested_representative_selection
reps: {cluster: factor}, per-fold reps, final reps
weights: {cluster: weight}, intercept, nonzero_count
cv: lambda grid, folds, model vs ma60 precision
baseline: ma60, equal_weight_9reps
evaluation: full/train/oos precision, delta vs ma60, ci95, p_gt0,
            delta vs equal, net, rank_ic
summary: decision
```

- 运行前本文件保持 `preregistered_not_run`；运行后只回填读数。
- 生产零改动。

## 7. 限制（预先登记）

1. 2026 已被前序研究看过；OOS 是事后窗口，不是新鲜确认性 OOS。
2. 每簇只保留一个代表，会丢弃簇内其它信息；这是主动降维/去冗余，
   不是“找到簇内最优组合”。
3. 代表按训练 IC 选，仍有选择偏差；CV 内嵌套只能降低、不能消除。
4. 只做 9 维非负线性 logistic；没有行业/市值中性化、没有因子正交化、
   没有风险模型/组合优化；只回答 Node 2 排序。
5. 9 个簇中簇 3/4/8/9/10 只有一个成员，去重后等价单因子；
   簇 6 的代表可能仍与 ma60 相关。
6. 候选域为全有效板块，不做 union；最终 K=30。
7. 不含 S/T、Y&S、top5、Node 6；不构成生产建议。
8. CV 边界依赖 `000905.SH` 日历与 valid-U5-day 交叉一致；数据更新后
   若边界附近新增无效日，必须重新核对。
