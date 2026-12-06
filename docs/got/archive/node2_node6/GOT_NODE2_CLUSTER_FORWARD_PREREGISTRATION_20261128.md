# GOT Node 2 ma60 基底 + 非簇6簇分数顺序前向预注册（2026-11-28）

- 日期：2026-11-28
- 状态：**executed_exploratory**；已跑，见
  `GOT_NODE2_CLUSTER_FORWARD_REPORT_20261128.md`；不切生产
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_CLUSTER_DEDUP_9SCORE_PREREGISTRATION_20261128.md`（9 维同时拟合，未运行）
  - `GOT_NODE2_TRAINED_WEIGHT_UNION_REPORT_20261128.md`
  - `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`

## 0. 问题

以 ma60 为固定基底，对 V3 的其它簇逐个做 **forward stagewise**：
每次加一个簇分数（带一个非负 λ），验证无增益就停。

本实验只回答：

> 不把 9/47 个因子同时拟合，而是以 ma60 为锚、按**训练期重合度从低到高**
> 逐个加入非簇6的簇分数，能否在 OOS 的 K=30 上超过 ma60？

这不是：
- 不是 30 成员簇均值；
- 不是 47 维同时 logistic；
- 不是按 OOS 重合度排序；
- 不是 OOS 调 λ；
- 不是 union 候选。

## 1. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子 | `WEIGHTED_KEYS` 47；方向已调整；缺失 0.5 |
| 主 target | `u5_top30` |
| K | **30** |
| train | 2024-07-17～2025-12-31，356 日 |
| CV 可用段 | `train_days[:-5]`，351 日；CV 最后日 2025-12-24 |
| CV 标签末端 | 2025-12-31；以 `000905.SH` 指数日历为准，并与 valid-U5-day 交叉校验 |
| 最终簇分数/顺序 | 只用 `train_days[:-5]`（351 日） |
| 最后 5 日 | 仅作 CV 边界隔离 buffer，不参与 CV/最终拟合 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary net；不参与闸门 |
| S/T | 不接入 |

## 2. 簇与簇分数（簇内去重）

V3 冻结 9 簇：

```text
簇1(2), 簇2(5), 簇3(1), 簇4(1), 簇5(5),
簇6(30), 簇8(1), 簇9(1), 簇10(1)
```

- **簇 6 是 ma60 所在簇**，本实验把 ma60 作为基底，**不再加入簇 6**，
  避免 double count；候选只有 **8 个非簇6簇**。
- 每簇做一个 **簇分数**，不再用 30 成员等权均值：
  - 对簇内因子矩阵（已方向调整的 midrank x）做中心化；
  - 取 **第一主成分 PC1** 作为簇分数；
  - PC1 的符号对齐到“簇内因子均值”：若 `corr(PC1, mean_members) < 0`，翻转；
  - 簇分数在训练段按均值/标准差做 z-score，避免不同簇 PC1 方差不同
    导致 λ 不可比；
  - 单成员簇（3/4/8/9/10）就是该因子本身，同样做训练段 z-score；
  - PCA 只在训练数据上拟合，不使用 y；
  - 最终 PCA 只用 `train_days[:-5]`（351 日）；OOS 不参与。
- 这样每簇只保留一个去冗余的连续分数，避免 30 成员等权/高重合重复计权。

## 3. 顺序：训练期与 ma60 的 K30 重合度从低到高

- 在 `train_days[:-5]` 上，对每个非簇6簇分数取 top30；
- 计算该 top30 与 **ma60 top30** 的日重合率：
  `|top30_cluster ∩ top30_ma60| / 30`；
- 按训练期平均重合率 **升序**排序（最低的先加）；
- 并列按簇标签升序；
- **不使用 OOS overlap 排序**；2026 只用于最终评估。

这是预注册的 heuristic：低重合代表“不同”，不代表“更好”；
每一步仍必须通过验证增益闸门。

## 4. 顺序 forward stagewise

### 4.1 分数

```text
base_i = (x_ma60,i - 0.5)
S_i(0) = base_i
S_i(k) = base_i + Σ_{j<=k} λ_j * C_i,j
```

- `C_i,j` 是第 j 个被加入簇的簇分数（中心化）；
- `λ_j >= 0`；
- ma60 系数固定为 **1**；
- 只加一个簇分数/步，不重新调已加入的 λ。

### 4.2 每步选择 λ

- λ 网格：**{0.05, 0.1, 0.2, 0.3, 0.5}**；
- 对当前候选簇，按顺序：
  - 对每个 λ，计算 `S_current + λ*C_j`；
  - 用 4 折 purged CV 的验证段逐日 precision@30 均值；
  - 选验证均值最高的 λ；并列取 **较小 λ**；
- 只有同时满足以下才接受该簇：
  1. 相对当前序列的验证均值增益 **> 0**；
  2. 4 折中至少 **3 折** 的验证 precision 增益 > 0；
  3. λ > 0；
- 否则 **停止**，不再尝试后续簇；
- 最多 8 步。

- 这是 forward stagewise，不是联合优化；顺序依赖和选择偏差要报告。
- CV 验证段只用于选择 λ/停止；OOS 完全不参与。
- 最终序列使用 CV 选择出的 λ/停止点；OOS 只评估一次。

## 5. 基线与评估

### 5.1 基线

1. **ma60** 单因子 top30；
2. **8 簇分数等权**：`mean_{8 clusters} C_j` top30（secondary）；
3. **顺序前向模型**：base + 接受的 λ*C_j top30（primary）。

### 5.2 主指标与闸门

- 每日 top30 与 `y_set` 的 precision@30；U5 下 precision=recall；
- 主比较：顺序前向模型 vs ma60 的逐日配对差；
- block bootstrap：块长 5，2000 次，seed 42；
- 主闸门（全满足）：
  1. 最终序列的 CV precision > ma60 CV precision（同折同验证日）；
  2. OOS Δ > 0；
  3. OOS CI95 下界 > 0；
  4. 单 primary 的 one-sided `p_gt0 < 0.05`。
- 本实验只有一个 primary；不做 BH-FDR；8 簇等权不作通过条件。
- 不因 OOS 结果回写顺序、λ、停止点或簇分数。

### 5.3 Secondary

- 模型 vs 8 簇等权；
- full/train/OOS precision、top30 net（0.2%）、rankIC；
- 逐步选择路径：簇、λ、CV 增益、正增益折数；
- 分年/regime 描述。

## 6. 判定与停止

- **没有簇被接受 / 最终无过闸**：
  - 记录“ma60 基底 + 非簇6簇顺序前向无增量”；
  - 停止本阶梯；不再尝试簇6残差、不改顺序、不扩 λ、不回头 OOS 调参。
- **过闸**：
  - 只记录 `eligible_for_fresh_confirmation_not_production`；
  - 不切生产、不进 shadow、不改 `_pre_rank_features`；
  - 下一轮必须使用未参与本轮选择的新数据/前瞻窗口，另写确认性预注册。
- **8 簇等权过闸**：只说明简单 composite 有效，不能算顺序前向的功劳。

## 7. 产物

- 脚本：`scripts/audit_node2_cluster_forward.py`（本预注册后创建/执行）
- JSON：`data/_replay/node2_cluster_forward.json`
- 报告：`docs/got/plans/GOT_NODE2_CLUSTER_FORWARD_REPORT_20261128.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, factors_sha256, k, train/cv/oos windows,
      cv_label_end, calendar_source, n_candidate_clusters, lambda_grid,
      order_rule, pca_fit_days
clusters: cluster, members, pca_sign, train_overlap_with_ma60, order
steps: cluster, lambda, cv_before, cv_after, gain, positive_folds, accepted
final: sequence, weights, intercept/anchors
baseline: ma60, equal_weight_8clusters
evaluation: full/train/oos precision, delta vs ma60, ci95, p_gt0,
            delta vs equal, net, rank_ic
summary: decision
```

- 运行前本文件保持 `preregistered_not_run`；运行后只回填读数。
- 生产零改动。

## 8. 限制（预先登记）

1. 2026 已被前序研究看过；OOS 是事后窗口，不是新鲜确认性 OOS。
2. 低重合只是“不同”，不是“有效”；顺序按低重合是预注册 heuristic，
   每一步仍以 CV 增益为闸门。
3. 顺序 forward 8 步有选择偏差/多重比较；CV 只能降低、不能消除。
4. 簇分数用 PC1，会丢弃簇内非线性/次要信息；符号对齐固定。
5. 排除簇6（ma60 所在簇），所以不是“所有簇都加权”；簇6残差未测。
6. 没有行业/市值中性化、因子正交化、风险模型/组合优化；只回答 Node 2 排序。
7. 最终 K=30；全有效板块评分，不做 union。
8. 最后 5 个训练日只作 CV 边界隔离 buffer，不参与 CV/最终拟合。
9. **Transductive 无监督预处理限制**：PC1 载荷、z-score 参数和顺序排序都
   在完整 `train_days[:-5]`（351 日）上拟合；4 折验证段的**特征分布**会进入
   PCA/标准化/排序（但不使用验证标签）。因此验证段不是完全独立；
   这是无监督 transductive preprocessing，不是标签泄漏。若要求严格 fold-local，
   需每折重算 PC1/顺序，本预注册不采用该版本。
