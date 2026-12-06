# GOT Node 2 47+25 全量重聚簇代表因子全子集预注册（2026-11-29）

- 日期：2026-11-29
- 状态：**executed_exploratory**；结果见
  `GOT_NODE2_UNIFIED72_CLUSTER_REPORT_20261129.md`
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`（Y_high 冻结）
  - `GOT_NODE2_CLUSTER_DEDUP_9SCORE_PREREGISTRATION_20261128.md`（旧簇代表按训练 IC vs U5）
  - `GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`（25 经典因子）
  - `GOT_NODE2_TECH_CLUSTER_YHIGH_REEVAL_PREREGISTRATION_20261128.md`（Y_high 修正）

## 0. 问题

47 个现有 GOT 因子 + 25 个经典技术因子 = **72 个候选因子**，数量过多且高度相关。
本实验只回答：

> 把 72 个因子在训练段**重新聚簇**，每簇只留一个代表，
> 再用这些代表做**全部非空等权子集**，在冻结 `Y_high=U5 top30` 上
> 是否有任何子集能超过 ma60？

这不是：
- 不是沿用旧 9 簇或新 8 簇；
- 不是 47/25 分两套各跑一次；
- 不是权重学习、顺序 forward、λ/停止点；
- 不是 OOS 选代表或选子集。

## 1. 修正两个口径问题

### 1.1 Target

统一使用 **Y_high**：

\[
U_5(i,t)=\frac{r_{i,t+1\to t+5}-r_{000905,t+1\to t+5}}{\sigma_{i,t}\sqrt5}
\]

- 每日 U5 top30；
- K=30；
- `precision@30 = |top30 ∩ Y_t| / 30`；
- 不使用 quiet8、不使用 raw ret5 作为决策 target。

### 1.2 代表选择

旧 9 簇去重预注册按 **训练段 IC vs U5** 选代表；
经典技术簇脚本却按 **raw ret5** 算 `factor_ic`。本轮统一为：

```text
rep(c) = argmax_f mean_t Spearman(rank_pct_f(t), U5(t))
```

- 只用训练段 `train_days[:-5]`（351 日）；
- 不翻转方向；若簇内全为负 IC，仍选最高者；
- 并列：训练段 coverage 高者，再按 key 字典序；
- OOS 不参与代表选择。

## 2. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz` |
| 现有因子 | `WEIGHTED_KEYS` 47，midrank/方向已处理，缺失 0.5 |
| 经典因子 | 25 个，`compute_factors()` 现算，日截面 pct，缺失 0.5 |
| 因子总数 | **72** |
| target | `Y_high = 每日 U5 top30` |
| K | 30 |
| train | 2024-07-17～2025-12-31，356 日 |
| 代表/聚类拟合 | `train_days[:-5]`，351 日 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary；不参与主闸门 |
| S/T | 不接入 |

## 3. 72 因子重聚簇

1. 47 个现有因子取 `x`（已是训练/验证一致的 midrank 口径）；
2. 25 个经典因子按日截面百分位排名，方向调整，缺失 0.5；
3. 合并为 `pct72`；
4. 训练段 `train_days[:-5]` 的每日截面 Spearman 相关；
5. 对 351 日相关取平均，`d = 1 - avg_corr`；
6. **average linkage** 层次聚类；
7. **K=10 固定**（不是按 OOS 选；72 因子降为 10 个代表；1023 个子集）。

K=10 的理由：旧 47 因子是 9 簇，25 经典因子新增一个独立技术簇；
本轮固定 10，不做 K 搜索、不做 silhouette 选 K、不按 OOS 调 K。

## 4. 代表因子

每簇一个代表，选择规则：

```text
1. 训练段 mean rank IC vs U5 最高
2. IC 并列（<1e-9）看训练段 coverage 高
3. 再并列按 key 字典序
```

- 不翻转方向；
- 不做簇均值/PC1；
- 代表输出仍为日截面 pct；
- 记录每簇成员、代表、IC、coverage。

## 5. 全子集

10 个代表，非空子集：

\[
2^{10}-1 = 1023
\]

- 每个子集等权 `score=mean(rep)`；
- top30；并列按 code 升序；
- 不学权重、不做顺序 forward、不做 λ；
- 1023 个全部报告，不按 OOS 选子集。

## 6. 评估与多重比较

- 每日 `precision@30` 对 Y_high；
- full / train / OOS；
- OOS 配对差 vs ma60；
- block bootstrap：块长 5，2000 次，seed 42；
- **1023 个 p_gt0 一次 BH-FDR**；
- 通过条件（全满足）：
  1. OOS Δ > 0；
  2. OOS CI95 下界 > 0；
  3. BH q < 0.10。
- 不按 OOS 选子集；1023 个都报告。

## 7. 判定

- 无子集过闸：`stop_no_unified72_increment`；不切生产。
- 有子集过闸：只标记 `eligible_for_fresh_confirmation_not_production`；
  不切生产、不进 shadow、不改 `_pre_rank_features`；
  下一轮必须用未参与本轮选择的新数据/前瞻窗口。

## 8. 产物

- 脚本：`scripts/audit_node2_unified72_cluster.py`
- JSON：`data/_replay/node2_unified72_cluster.json`
- 报告：`docs/got/plans/GOT_NODE2_UNIFIED72_CLUSTER_REPORT_20261129.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, n_factors=72, n_clusters=10, n_subsets=1023,
      target=Y_high, rep_selection=train IC vs U5, train/oos windows
clusters: cluster, members, representative, rep_train_ic_u5, coverage
baseline: ma60
subsets: mask, reps, full/train/oos precision,
         delta_vs_ma60_pp, ci95, p_gt0, q_bh, pass
summary: tested, pass_count, pass_masks, decision
```

## 9. 预先登记的限制

1. 2026 OOS 已被前序研究看过；本轮不是新鲜确认性 OOS。
2. 72 因子包含语义重复（现有趋势/波动/广度 + 经典趋势/振荡/量价）；
   聚类只能处理相关性，不能消除因子定义重叠。
3. 25 经典因子覆盖不齐（如 `high52_prox` 约 58.5%），缺失填 0.5 可能影响
   相关矩阵和代表选择。
4. 每簇只留一个代表，会丢弃簇内其它信息；这是主动降维，不是找簇内最优组合。
5. K=10 是预先固定的工程折中，不是统计最优簇数；不做 K 搜索。
6. 1023 个等权子集 + BH；即使 q 过闸，也只能当下一轮候选。
7. 不含 S/T、Y&S、top5、Node 6；不构成生产建议。
8. 不接生产、不写 DB、不改归档。

## 10. 质量对比实测结果（执行后回填）

- **旧 47 因子（Y_high 口径）**：旧 9 簇 511 子集 **0 过闸**，最佳 `{6,9}` **16.650%**；
  ma60 full **13.796%**（旧 9cluster JSON）；旧簇 6 PC1 2026 **16.399%**
  （CLUSTER6 报告）。旧簇 6 含 `c_ma60_bias`，最佳子集接近 ma60，不构成独立增量。
- **新 25 经典因子（raw ret5 IC 口径）**：初版训练 IC 为 raw ret5 口径；
  quiet8 最佳 19.69% vs ma60 21.65%，255 个 Δ 全负。
  这是 off-spec target，不能当作 Y_high 结果；经典 25 在统一 72 前**没有独立的
  Y_high 代表结果**。
- **统一 72（Y_high 口径）**：1023 子集 **0 过闸**，最佳 **16.164%**，ma60 **16.683%**；
  1023 个 Δ 全负，BH q 全 1.0。

旧/新/统一三组 target 不同，不能把不同 target 的 OOS 数字直接排名；
质量结论以同 target 的 Y_high 结果为准。
