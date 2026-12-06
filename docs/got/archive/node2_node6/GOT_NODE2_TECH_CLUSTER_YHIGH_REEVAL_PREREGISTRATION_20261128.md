# GOT Node 2 技术簇代表因子 — 按冻结 Y_high 复核预注册（2026-11-28）

- 日期：2026-11-28
- 状态：**preregistered_not_run**
- 性质：offline / correction；不切生产、不改 `_pre_rank_features`、不写 DB/归档
- 上游：
  - `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`（Y/S/T 定稿）
  - `GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`（25 因子/8 簇/代表）
  - `GOT_NODE2_TECH_CLUSTER_SUBSETS_REPORT_20261128.md`（初版 quiet8 读数）

## 0. 修正原因

`GOT_NODE2_YS_TARGET_VALIDATION_20261127.md` 已冻结：

```text
Y_high          = 每日 U5 top30（N=5，K=30）
S_steady        = 收阳天数比例 >= 80%
T_tradability   = T_score >= 0.4 + 20 日均额 >= 1 亿
联合 gate       = Y_high & S & T
quiet8          = 旧 control，不再作为 Y
```

初版技术簇报告把 `quiet8 recall` 当主指标，是**口径错误**，不是新 Y。
本复核不改 Y，只把同一批 255 个代表子集重新按冻结 `Y_high` 评估。

## 1. 冻结目标

\[
U_5(i,t)=\frac{r_{i,t+1\to t+5}-r_{000905,t+1\to t+5}}{\sigma_{i,t}\sqrt5}
\]

- `Y_high`：每日 \(U_5\) top30；K=30；标签集合 \(Y_t\)。
- 主指标：`precision@30 = |top30_score ∩ Y_t| / 30`（Y 固定 30 个，precision=recall）。
- 不使用 S/T 过滤；S/T 是执行/稳健门控，本轮只复核 Y_high 排序。
- 不使用 quiet8 作为决策指标；旧 quiet8 结果只作 off-spec control。

## 2. 冻结数据与切分

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz` |
| 板块缓存 | `data/_replay/board_ohlcv_cache.json` |
| 目标 | `Y_high=每日 U5 top30`，N=5，K=30 |
| train | 2024-07-17～2025-12-31 |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 基准 | ma60_bias |
| 成本 | 不参与主指标 |

## 3. 冻结的 8 个代表

不重新聚簇、不重新选代表；直接复用初版技术簇的 8 个代表：

```text
trend_r2_20
high52_prox
aroon_osc25
donchian20
cmf20
vrsi14
realized_vol20
gap5
```

簇成员、代表选择、25 因子公式、方向、缺失 0.5、日截面 midrank 全部沿用初版；
本复核只换 Y，不重选。

## 4. 全排列 → 255 子集

8 个代表等权：

```text
score_S = mean(rep_pct for rep in S)
```

- 非空子集 \(2^8-1=255\)；
- 8! 个顺序在等权加法下无影响，退化为 255 个子集；
- 不做权重学习、不做顺序 λ/停止、不调 K。

## 5. 评估与多重比较

- 每个子集每日 top30，按 `precision@30` 对 `Y_high`；
- OOS 199 日，日等权；
- 同日配对差 vs ma60；
- block bootstrap：块长 5，2000 次，seed 42；
- **255 个子集全部**做 bootstrap/BH（不再只做 top20）；
- 255 个 `p_gt0` 一次 BH-FDR；
- 通过条件：
  1. OOS Δ > 0；
  2. CI95 下界 > 0；
  3. q_BH < 0.10。
- 不按 OOS 选子集；255 个全部报告。

## 6. 判定

- 无子集过闸：`stop_no_yhigh_increment`；不切生产。
- 有子集过闸：只标记 `eligible_for_fresh_confirmation_not_production`；
  不切换，下一轮用新数据/前瞻窗口。
- 不在同一 OOS 上继续调簇/代表/权重/阈值。

## 7. 产物

- 脚本：`scripts/audit_node2_tech_cluster_yhigh.py`
- JSON：`data/_replay/node2_tech_cluster_yhigh.json`
- 报告：`docs/got/plans/GOT_NODE2_TECH_CLUSTER_YHIGH_REEVAL_REPORT_20261128.md`

JSON 包含：

```text
meta: target=Y_high, formula, dataset_sha256, train/oos, K, n_reps=8, n_subsets=255
clusters: representatives (frozen)
baseline: ma60 precision
subsets: mask, reps, full/train/oos precision,
         delta_vs_ma60_pp, ci95, p_gt0, q_bh, pass
summary: tested, pass_count, pass_masks, decision
```

## 8. 限制

1. 2026 OOS 已被前序研究看过；本轮是**修正性复核**，不是新鲜样本。
2. 只复核 Y_high；S/T 不参与，因为 S/T 的重叠验证窗口只有 2026-06～11 的 104 日，
   不能与 199 日 Y_high 直接混算。
3. 8 个代表来自初版训练段聚簇；本轮不重新选代表，避免二次选择。
4. 255 个子集全族 BH；若全不过，不继续在同一 OOS 上挑子集。
5. 等权组合不代表最优权重；不学权重、不调阈值。
6. 旧 quiet8 读数只作为 off-spec control；不作为本实验结论。
