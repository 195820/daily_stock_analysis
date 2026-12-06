# GOT Node 2 训练期学权重 + union 候选 + K30 预注册（2026-11-28）

- 日期：2026-11-28
- 状态：**executed_exploratory**；已跑，见
  `GOT_NODE2_TRAINED_WEIGHT_UNION_REPORT_20261128.md`；不切生产
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_REPORT_20261127.md`
  - `GOT_NODE2_MA60_CMA20_STACK_REPORT_20261127.md`
  - `GOT_NODE2_COMBINATION_UNION_REPORT_20261117.md`

## 0. 问题

前一版 `0.1` 是 CV 网格选出的 rank tilt，不是训练期估计的权重；union 也没有
和最终 K=30 排序绑定。本实验按用户要求，正式做一版：

> **候选集用 union 扩集；权重只用训练期标签学习；最终仍取 K=30。**
> 回答：训练期学出的非负线性权重，能否在 OOS 上把 union 候选里的
> 高收益板块排进 top30，并超过 ma60。

这不是：
- 不是用 OOS 的“高召回板块”回调权重；
- 不是手调 λ；
- 不是把 union 直接当最终选择集；
- 不是 47×11 因子/λ 搜索。

## 1. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子 | `WEIGHTED_KEYS` 47 个；方向已调整；缺失 0.5 |
| 主 target | `u5_top30`（每日 U5 top30） |
| 最终 K | **30** |
| train | 2024-07-17～2025-12-31，356 日 |
| CV 可用段 | `train_days[:-5]`，351 日；CV 最后日 2025-12-24 |
| CV 标签末端 | 2025-12-31；以 `000905.SH` 指数日历为准，并与 valid-U5-day 交叉校验 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary net；不参与主闸门 |
| S/T | 不接入 |

## 2. 候选 union（只用因子值，不用标签）

每日对 47 个因子各取 top30：

```text
U_t = ⋃_{f=1..47} top30_{f,t}
```

- 每个因子单独排序，方向已按 spec 调整；
- 并列按板块 code 升序；
- `U_t` 是候选域，**不读取 y/未来收益**；
- final 仍从 `U_t` 中选 top30；不是把 `U_t` 全部保留；
- 记录每日 `|U_t|`、候选覆盖率；这是候选生成，不是策略收益。

## 3. 模型：训练期学非负线性权重

### 3.1 分数

对候选域内的板块 \(i\)：

```text
S_i = Σ_f w_f * x_i,f + b
w_f >= 0
```

- `x` 是冻结的每日截面 midrank 百分位，方向已调整；
- `w` 只用训练期标签学习；
- `b` 截距；
- 非负权重，避免 OOS 符号翻转；
- 没有手调 λ；没有用 OOS 标签。

### 3.2 训练目标

候选域内做 **class-balanced L2 logistic**：

- 正例：`y_set`（U5 top30）；
- 负例：候选域内非 y；
- 正例总权重 0.5、负例总权重 0.5（按训练段全局计算）；
- L2 只罚权重，不罚截距；
- 使用现有 `fit_weighted_logistic`（L-BFGS-B，非负 bounds）。

### 3.3 正则化 λ

- λ 网格：**{0.01, 0.1, 1.0, 10.0}**；
- 4 折 purged CV 选择 λ；
- 每折 `tr_days=cv_days[:cut-5]`，`val_days=cv_days[cut:end]`；
- CV 指标：验证段逐日 top30 precision@30 的均值；
- 并列取**较大 λ**（更强正则，避免边界小 λ）；
- λ 选定后，最终权重只在 `train_days[:-5]`（351 日）上拟合；
- OOS 不参与 λ 选择、不参与权重拟合。

## 4. 基线与评估

### 4.1 基线

1. **ma60**：`c_ma60_bias` 单因子 top30（全行，不是候选域）；
2. **等权 47 因子**：候选域内 `mean_f x_f` 排序 top30；
3. 训练权重模型：候选域内 `x @ w + b` 排序 top30。

- ma60 是生产 incumbent baseline；
- 等权是多因子 composite baseline；
- 训练权重模型是 primary。

### 4.2 主指标

- 每日 top30 vs `y_set` 的 precision@30；U5 下 precision=recall；
- 主比较：训练权重模型 vs ma60 的**逐日配对差**；
- `block_bootstrap_stats`：块长 5，2000 次，seed 42；
- 记录 mean、CI95、p_gt0、p_lt0、n_days；
- 主闸门（全部满足）：
  1. CV 选出的 λ 下，模型 CV precision > ma60 CV precision（同折同验证日）；
  2. OOS Δ > 0；
  3. OOS CI95 下界 > 0；
  4. 单 primary 的 one-sided `p_gt0 < 0.05`。
- 本实验只有一个 primary，**不做 BH-FDR**；等权/描述性结果不作通过条件。
- 不把“OOS 结果好”回写 λ/权重/候选集。

### 4.3 Secondary（不参与闸门）

- 模型 vs 等权 47 因子的 OOS 配对差；
- full/train/OOS precision、top30 net（0.2% 成本）、rankIC；
- 权重非零数、权重排序、候选域大小；
- 分年/regime 描述。

## 5. 判定与停止

- **无过闸**：
  - 记录“训练期权重 + union + K30 无增量”；
  - 停止本阶梯；不追加新模型、不调 λ、不换目标、不在 OOS 上调权重。
- **过闸**：
  - 只记录为 `eligible_for_fresh_confirmation_not_production`；
  - 不切生产、不进 shadow、不改 `_pre_rank_features`；
  - 下一轮必须使用未参与本轮选择的新数据/前瞻窗口，另写确认性预注册。
- **等权 baseline 过闸**：仅说明简单 composite 有效，不能把它当训练权重模型的功劳。

## 6. 产物

- 脚本：`scripts/audit_node2_trained_weight_union.py`
- JSON：`data/_replay/node2_trained_weight_union.json`
- 报告：`docs/got/plans/GOT_NODE2_TRAINED_WEIGHT_UNION_REPORT_20261128.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, factors_sha256, k, train/cv/oos windows,
      cv_label_end, calendar_source, union_size stats, lambda_grid,
      model, n_features, n_train_rows
weights: {factor: weight}, intercept, nonzero_count
cv: lambda grid, folds, model vs ma60 precision
baseline: ma60, equal_weight
evaluation: full/train/oos precision, delta vs ma60, ci95, p_gt0,
            delta vs equal, net, rank_ic
summary: decision
```

- 运行前本文件保持 `preregistered_not_run`；运行后只回填读数。
- 生产零改动。

## 7. 限制（预先登记）

1. 2026 已被前序研究看过；OOS 是事后窗口，不是新鲜确认性 OOS。
2. 候选 union 由 47 个因子 top30 组成，可能接近全宇宙；候选覆盖率和
   换手/成本需单独看。
3. 模型是非负线性 logistic，不是完整风险模型；没有行业/市值中性化、
   没有因子正交化、没有组合优化；只回答 Node 2 排序。
4. 47 个因子高度相关；非负权重 + L2 仍可能过拟合训练段。
5. 只选 λ 一个超参数；不做因子搜索、不做权重网格、不做 OOS 调参。
6. 候选域若未包含某些未来高收益板块，模型无法选中；这是 union 的硬边界。
7. 不含 S/T、Y&S、top5、Node 6；不构成生产建议。
8. CV 边界依赖 `000905.SH` 日历与 valid-U5-day 交叉一致；数据集更新后
   若边界附近新增无效日，必须重新核对。
