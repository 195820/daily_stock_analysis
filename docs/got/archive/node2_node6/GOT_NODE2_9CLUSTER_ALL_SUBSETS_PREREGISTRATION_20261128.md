# GOT Node 2 9 簇直接全子集穷举预注册（2026-11-28）

- 日期：2026-11-28
- 状态：**executed_exploratory**；已跑，见
  `GOT_NODE2_9CLUSTER_ALL_SUBSETS_REPORT_20261128.md`；不切生产
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_CLUSTER6_ALL_SUBSETS_REPORT_20261128.md`
  - `GOT_NODE2_CLUSTER_ALL_REPORT_20261128.md`
  - `GOT_NODE2_CLUSTER_DEDUP_9SCORE_PREREGISTRATION_20261128.md`

## 0. “全排列”的口径

用户要求“不用 ma60 做基底，直接 9 个簇做全排列”。

- 若每个簇以**等权加法**进入，9! 个顺序对最终分数没有影响；
  全排列退化为 **2^9−1 = 511 个非空子集**；
- 本实验穷举 **511 个非空子集**，不是 362880 个顺序模型；
- 若未来做“顺序改变 λ/停止点”的 9! forward，那是另一类模型，本预注册不覆盖。

本实验回答：

> 9 个簇分数直接做等权组合，**不使用 ma60 基底**，
> 是否有任何非空子集能在 OOS K=30 上超过 ma60 单因子？

## 1. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子 | `WEIGHTED_KEYS` 47；方向已调整；缺失 0.5 |
| 主 target | `u5_top30` |
| K | **30** |
| train | 2024-07-17～2025-12-31，356 日 |
| PCA/标准化 | 只用 `train_days[:-5]`（351 日） |
| CV 可用段 | `train_days[:-5]`，351 日；CV 最后日 2025-12-24 |
| CV 标签末端 | 2025-12-31；000905.SH 日历 + valid-U5-day 交叉 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary net；不参与闸门 |
| S/T | 不接入 |

## 2. 9 个簇分数

V3 9 簇：

```text
簇1(2), 簇2(5), 簇3(1), 簇4(1), 簇5(5),
簇6(30), 簇8(1), 簇9(1), 簇10(1)
```

- 每簇一个 PC1 簇分数：
  - 簇内因子矩阵中心化；PC1；
  - 符号对齐到簇内均值；
  - 训练段 z-score；
  - 单成员簇就是该因子本身；
  - PCA 只用 351 日训练段，不使用 y。
- 没有 ma60 基底；簇6 也是普通候选之一。

## 3. 穷举 511 个非空子集

对每个非空子集 \(S\)：

```text
score_S = mean_{c∈S} C_c
```

- 等权；子集大小 1..9；
- 空集不评估；
- top30；并列按 code 升序；
- 不学权重、不做顺序 forward、不做 λ。

## 4. 评估与多重比较

- 对每个子集：
  - CV 段逐日 precision@30（4 折；仅描述，不选子集）；
  - full/train/OOS precision@30；
  - OOS 配对差 vs **ma60**：
    `Δ_t = precision_subset(t) − precision_ma60(t)`；
  - block bootstrap：块长 5，2000 次，seed 42；
  - full/OOS net（0.2%）、rankIC。
- 511 个 OOS `p_gt0` 一次 BH-FDR；
- 通过条件（全满足）：
  1. OOS Δ > 0；
  2. OOS CI95 下界 > 0；
  3. BH q < 0.10。
- **不按 OOS 选子集**；511 个都报告，q 为全家族校正。

## 5. 判定

- **无子集过闸**：
  - 记录“9 簇直接全子集无增量”；
  - 不在同一 OOS 上继续调权重/挑子集/做二次选择。
- **有子集过闸**：
  - 只标记 `eligible_for_fresh_confirmation_not_production`；
  - 不切生产、不进 shadow、不改 `_pre_rank_features`；
  - 下一轮必须用未参与本轮选择的新数据/前瞻窗口。
- 若多个子集过闸，只报告多个独立候选，不在本 OOS 上再组合。

## 6. 产物

- 脚本：`scripts/audit_node2_9cluster_all_subsets.py`
- JSON：`data/_replay/node2_9cluster_all_subsets.json`
- 报告：`docs/got/plans/GOT_NODE2_9CLUSTER_ALL_SUBSETS_REPORT_20261128.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, factors_sha256, k, train/cv/oos windows,
      cv_label_end, calendar_source, n_subsets, pca_fit_days,
      transductive_unsupervised_preprocessing
clusters: cluster, members, sign, top_loadings
baseline: ma60; equal_weight_all9
subsets: mask, clusters, cv, full/train/oos precision,
         delta_vs_ma60, ci95, p_gt0, q_bh, pass,
         net, rank_ic
summary: tested, pass_count, pass_masks, decision
```

- 运行前本文件保持 `preregistered_not_run`；运行后只回填读数。
- 生产零改动。

## 7. 限制

1. 2026 已被前序研究看过；OOS 是事后窗口，不是新鲜确认性 OOS。
2. 511 个子集的 OOS 搜索 + BH；即使 q 过闸，也只能当下一轮候选。
3. 等权加法不是最优权重；不做权重学习，不能回答“最优权重”问题。
4. 簇6 是 30 因子 PC1，包含 ma60；与 ma60 相关但不相同。
5. PCA/z-score 为 transductive 无监督预处理；验证段特征进入预处理，不使用标签。
6. 没有行业/市值中性化、因子正交化、风险模型/组合优化。
7. 不含 S/T、Y&S、top5、Node 6。
8. 最后 5 个训练日只作 CV 边界 buffer，不参与 PCA/CV/OOS 拟合。
