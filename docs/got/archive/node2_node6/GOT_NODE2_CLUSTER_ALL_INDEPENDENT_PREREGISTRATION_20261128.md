# GOT Node 2 非簇6簇全试：独立单簇叠加预注册（2026-11-28）

- 日期：2026-11-28
- 状态：**executed_exploratory**；已跑，见
  `GOT_NODE2_CLUSTER_ALL_REPORT_20261128.md`；不切生产
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_CLUSTER_FORWARD_REPORT_20261128.md`
  - `GOT_NODE2_CLUSTER_FORWARD_PREREGISTRATION_20261128.md`
  - `GOT_NODE2_CLUSTER_DEDUP_9SCORE_PREREGISTRATION_20261128.md`

## 0. 问题

上一版顺序前向在第一个簇（簇 1）就触发停止规则，没有测其它簇。
本实验改为**独立单簇叠加**：对全部 8 个非簇6簇，各自单独以 ma60 为基底，
在训练期 CV 选 λ，然后在 OOS 各评估一次。

回答：

> 8 个非簇6簇中，是否有任何一个单独叠加到 ma60 上，
> 能在同 K、同 OOS 上超过 ma60？

这不是：
- 不是顺序 forward；没有“先加哪个”的路径依赖；
- 不是把 8 个簇一起拟合；
- 不是用 OOS 选 λ；
- 不是把多个通过簇继续组合（本阶段不做）。

## 1. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子 | `WEIGHTED_KEYS` 47；方向已调整；缺失 0.5 |
| 主 target | `u5_top30` |
| K | **30** |
| train | 2024-07-17～2025-12-31，356 日 |
| CV 可用段 | `train_days[:-5]`，351 日；CV 最后日 2025-12-24 |
| CV 标签末端 | 2025-12-31；000905.SH 指数日历 + valid-U5-day 交叉 |
| 最终 PCA/标准化 | 只用 `train_days[:-5]`（351 日） |
| 最后 5 日 | 仅作 CV 边界隔离 buffer，不参与 CV/最终拟合 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary net；不参与闸门 |
| S/T | 不接入 |

## 2. 簇分数（与上一版一致）

- V3 9 簇；**簇 6 = ma60 所在簇，排除**；候选 **8 个非簇6簇**：
  1/2/3/4/5/8/9/10。
- 每簇一个 PC1 簇分数：
  - 簇内因子矩阵中心化；PC1；
  - 符号对齐到簇内均值；
  - 训练段 z-score（避免 λ 尺度不可比）；
  - 单成员簇就是该因子本身；
  - PCA 只在 351 日训练段拟合，不使用 y。
- **Transductive 无监督预处理**：PCA/标准化使用完整 351 日训练段的特征分布，
  4 折验证段的特征进入预处理，但不使用验证标签。这是已登记限制。

## 3. 独立单簇叠加

对每个簇 \(c\)，单独定义：

```text
S_c,i(λ) = (x_i,ma60 - 0.5) + λ * C_c,i
λ ∈ {0.05, 0.1, 0.2, 0.3, 0.5}
```

- ma60 系数固定为 **1**；
- 每个簇独立选 λ，不联合拟合；
- 不允许负 λ，不翻符号；
- top30；并列按 code 升序；
- 每个簇只跑 **一个** CV 冻结的 λ；OOS 不扫 λ。

## 4. CV

- 4 折；`tr_days=cv_days[:cut-5]`，`val_days=cv_days[cut:end]`；
- CV 指标：验证段逐日 precision@30 的**折均值**；
- 对每个簇、每个 λ 计算 4 折均值；
- 选均值最高的 λ；并列取 **较小 λ**；
- 记录 `cv_before`（ma60）与 `cv_after`；
- 不因为 OOS 结果改 λ。

## 5. OOS 与多重比较

- 8 个簇，每个 OOS 199 日；
- 逐日配对差：
  `Δ_t = precision_candidate(t) − precision_ma60(t)`；
- block bootstrap：块长 5，2000 次，seed 42；
- 8 个 `p_gt0` 一次 BH-FDR；
- 每个簇的通过条件（全满足）：
  1. λ > 0；
  2. `cv_after > cv_before`（CV guard）；
  3. OOS Δ > 0；
  4. OOS CI95 下界 > 0；
  5. BH q < 0.10。
- 本阶段 primary family 是 **8 个簇**；不做 cluster1 特殊化。
- 若多个簇通过，只报告多个独立候选；**本阶段不把它们再组合**。

## 6. 判定

- **无簇过闸**：
  - 记录“8 个非簇6簇独立叠加均无增量”；
  - 停止本阶梯；不再换 λ、不翻符号、不把通过/失败簇组合。
- **有簇过闸**：
  - 标记 `eligible_for_fresh_confirmation_not_production`；
  - 不切生产、不进 shadow、不改 `_pre_rank_features`；
  - 下一轮必须用未参与本轮选择的新数据/前瞻窗口，另写确认性预注册；
  - **不在本 OOS 上继续把多个通过簇叠加**。

## 7. 产物

- 脚本：`scripts/audit_node2_cluster_all.py`
- JSON：`data/_replay/node2_cluster_all.json`
- 报告：`docs/got/plans/GOT_NODE2_CLUSTER_ALL_REPORT_20261128.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, factors_sha256, k, train/cv/oos windows,
      cv_label_end, calendar_source, n_candidates, lambda_grid, pca_fit_days,
      transductive_unsupervised_preprocessing
clusters: cluster, members, sign, train_overlap_with_ma60, top_loadings
arms: cluster, lambda_selected, cv_before, cv_after, cv_gain_pp,
      positive_folds, full/train/oos precision, delta_oos_pp, ci95,
      p_gt0, q_bh, pass
baseline: ma60, equal_weight_8clusters
summary: tested, pass_count, pass_clusters, decision
```

- 运行前本文件保持 `preregistered_not_run`；运行后只回填读数。
- 生产零改动。

## 8. 限制

1. 2026 已被前序研究看过；OOS 是事后窗口，不是新鲜确认性 OOS。
2. 8 个簇 × 5 λ 的 CV 选择 + 8 个 OOS 检验；BH 只覆盖 8 个最终 p，
   不覆盖 λ 搜索的全部选择偏差。
3. 独立单簇叠加不测试簇间交互；不能回答“多个簇组合”的问题。
4. 簇分数 PC1 + transductive 预处理；验证段特征进入 PCA/标准化，不使用标签。
5. 没有行业/市值中性化、因子正交化、风险模型/组合优化。
6. 不含 S/T、Y&S、top5、Node 6。
7. 低重合不是有效性的保证；每个簇仍以 CV/OOS 闸门为准。
8. 最后 5 个训练日只作 CV 边界 buffer，不参与 CV/最终拟合。
