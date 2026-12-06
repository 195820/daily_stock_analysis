# GOT Node 2 经典技术因子聚簇 + 代表因子全子集预注册（2026-11-28）

> ⚠️ **口径退役（2026-11-29）**：本文件的主指标 `quiet8`、次级 `raw ret5 top30`
> 均已退役，只能作历史诊断/对照，**不得再作为主 Y**。正式唯一目标是
> `Y_high = 每日 U5 top30`；正式 gate 是 `Y_high & S & T`。

- 日期：2026-11-28
- 状态：**executed_exploratory**；已跑，见
  `GOT_NODE2_TECH_CLUSTER_SUBSETS_REPORT_20261128.md`；不切生产
- 性质：offline / exploratory；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_TECHNICAL_FACTOR_GAP_AUDIT_20261128.md`
  - `GOT_NODE2_9CLUSTER_ALL_SUBSETS_REPORT_20261128.md`
  - `GOT_NODE2_FACTOR_CEILING_PREREGISTRATION_20261117.md`

## 0. 问题

前一轮把现有 9 个簇分数直接做全子集，OOS precision 没有超过 ma60。
本轮换一个口径：**先补经典技术因子，再聚簇，每簇只挑一个代表，做代表因子全子集，
主指标改看 T+5 的召回率（quiet8 recall@30）**。

回答：

> 经典技术因子里是否存在“簇代表因子”的等权子集，能在 T+5 quiet8 召回上
> 超过 ma60 单因子？

## 1. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/board_ohlcv_cache.json`（358 板 × 581 日） |
| 板块范围 | `_features_at` 当日可算截面（与既有 Node 2 研究一致） |
| 因子 | 下列 25 个经典技术因子；只用 `<= t` 数据 |
| 主标签 | **T+5 quiet8**：T+5 收益 ≥8% 且 T+1..T+5 无单日 close-to-close ≥4% |
| 容量日 | `1 ≤ |P_t| ≤ 30`；`recall@30 = |P_t∩top30|/|P_t|` |
| 次标签 | T+5 收益 top30 → recall@30（=precision@30） |
| train | 2024-07-17～2025-12-31 |
| OOS | 2026-01-05～2026-11-02 |
| K | 30 |
| 成本 | 不参与主指标；仅记录净收益时用 0.2% |

## 2. 25 个经典技术因子

```text
rsi14, kdj_j9, cci20, willr14, mfi14, cmf20,
dmi_spread14, aroon_osc25, donchian20, high52_prox,
realized_vol20, downside_vol20, maxdd60, ulcer20,
trend_r2_20, efficiency_20, trix12, cmo14, uo,
force13, pvt_slope20, vwap_dev20, vrsi14, gap5, clv5
```

方向：

- 正向：RSI、KDJ_J、CCI、WILLR、MFI、CMF、DMI spread、Aroon、Donchian、
  52周高点、趋势R²、效率、TRIX、CMO、UO、Force、PVT、VWAP偏离、VRSI、GAP、CLV；
- 负向：已实现波动、下行波动、最大回撤、Ulcer。

所有因子先做**当日截面 midrank 百分位**，负向因子取 `1−pct`；缺失填 0.5。
不使用未来数据；标签只用于训练段选代表，不参与因子计算。

## 3. 聚簇与代表因子

- 在**训练段**逐日计算 25 个因子的截面 Spearman 相关；
- 跨日平均相关矩阵；`1−ρ` 距离；average linkage；
- 固定切 **8 个簇**（`fcluster(maxclust=8)`）；
- 每簇选一个代表：
  1. 训练段逐日 `corr(factor_pct, T+5 收益)` 的均值（signed rank IC）；
  2. 取均值最高者；
  3. 并列：覆盖率（训练段非缺失比例）高者；
  4. 仍并列：因子 key 字典序。
- 代表选择只看训练段，OOS 不参与；不做 OOS 调簇/调代表。

## 4. 全排列 → 全子集

8 个代表因子，等权加法下 8! 个顺序对分数无影响，退化为：

```text
2^8 − 1 = 255 个非空子集
```

- 每个子集 `score = mean(rep_pct)`；
- top30；并列按 code 升序；
- 不做权重学习、不做顺序 λ/停止。

## 5. 评估与多重比较

- 主指标：T+5 quiet8 recall@30（容量日，日等权）；
- 次指标：T+5 top30 recall@30（全部可评估日）；
- 基线：ma60 top30；
- 255 个子集全部计算 OOS 点估计；
- **两阶段执行（2026-11-28 运行前修正）**：按点估计取 top 20 子集做
  block bootstrap / BH；`q` 为**探索性 top20 口径，不是 255 全族**；
  其余 235 个子集只报点估计，不报 CI/q；
- 每个 top20 子集 vs ma60 的逐日配对差；
- block bootstrap：块长 5，2000 次，seed 42；
- 255 个 `p_gt0` 一次 BH-FDR → 修正为 top20 `p_gt0` 一次 BH-FDR；
- 通过条件（全满足）：
  1. OOS Δ > 0；
  2. OOS CI95 下界 > 0；
  3. BH q < 0.10。
- **不按 OOS 选子集**；255 个都报告，q 为全家族校正。

## 6. 判定

- **无子集过闸**：`stop_no_tech_cluster_increment`；不在同一 OOS 上继续调。
- **有子集过闸**：只标记 `eligible_for_fresh_confirmation_not_production`；
  不切生产、不进 shadow、不改 `_pre_rank_features`；下一轮用新数据/前瞻窗口。

## 7. 产物

- 脚本：`scripts/audit_node2_tech_cluster_subsets_npz.py`（npz 快速版；
  旧 `audit_node2_tech_cluster_subsets.py` 仅保留因子计算工具）
- JSON：`data/_replay/node2_tech_cluster_subsets.json`
- 报告：`docs/got/plans/GOT_NODE2_TECH_CLUSTER_SUBSETS_REPORT_20261128.md`

```text
meta: status, dataset_sha256, train/oos, labels, K, n_factors, n_clusters
factors: key, direction, coverage, train_ic
clusters: cluster, members, representative, rep_train_ic
baseline: ma60_t5_quiet_recall30, ma60_top30_recall30
subsets: mask, reps, t5_quiet_recall30, t5_top30_recall30,
         delta_vs_ma60, ci95, p_gt0, q_bh, pass
summary: tested, pass_count, pass_masks, decision
```

## 8. 限制

1. 2026 OOS 已被前序研究看过；本轮再筛 255 个子集，选择偏差仍在。
2. 25 个经典因子只覆盖价量技术面，不含基本面/资金/情绪/行业中性化。
3. 板块级 OHLCV 没有个股换手率/流通股本/盘口，部分指标只能做板块代理。
4. 8 簇是固定切分；簇数/代表规则是预注册决定，不在 OOS 上改。
5. 等权子集不回答最优权重；不做顺序 forward/λ。
6. 主指标 T+5 quiet8 与生产 U5 top30 不同；两者都报告，但闸门只看 T+5 quiet8。
