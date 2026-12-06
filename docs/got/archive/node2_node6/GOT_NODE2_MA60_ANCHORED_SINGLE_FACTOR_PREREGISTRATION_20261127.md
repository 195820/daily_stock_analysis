# GOT Node 2 ma60 锚定 + 单因子 λ 扫描预注册（2026-11-27）

- 日期：2026-11-27
- 状态：**executed_exploratory**；已按本协议跑全量，见
  `GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_REPORT_20261127.md`；不切生产
- 性质：offline / exploratory；**不改 `_pre_rank_features`、不写 DB/归档、不进生产**
- 上游：
  - `GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_REPORT_20261127.md`
  - `GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md`
  - `GOT_NODE2_NEW_Y_COMPOSITE_V2_REPORT_20261127.md`
  - `GOT_NODE2_MA60_RANKING_PROMOTION_20261118.md`

## 0. 问题

当前生产短名单主键是单因子 `c_ma60_bias`（`ma60`）。本实验只回答一个增量问题：

> 在 **ma60 始终保留** 的前提下，逐个加入 **一个** 因子并扫权重 λ，
> 是否有任何一个因子能在相同 K=30、相同股票池、相同 OOS 上，
> 把 top30 的命中数显著抬高于 ma60 单因子？

这是 **ma60-anchored single-factor increment**，不是：

- 不是 47 因子复合；
- 不是 9 簇均值；
- 不是 `rep9` / `cluster9` / V3 logit；
- 不是 ma60 + 多因子联合搜索；
- 不是 AND 硬门槛（AND 是子集，召回机械不增）。

## 1. 冻结数据与目标

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子值 | 每日截面 midrank 百分位，方向已按因子 spec 调整；缺失填 0.5；不再翻符号/再标准化 |
| 因子列 | `src/got/node2/constants.py` 的 `WEIGHTED_KEYS`，共 **47** 个 |
| 主 target | `u5_top30`：每日 U5 top30（U5 = 5 日超额 / 20 日波动 / √5） |
| 主 K | **30** |
| 训练 | 2024-07-17～2025-12-31，356 日 |
| CV 可用训练段 | `train_days[:-5]`，**351 日**；最后 5 个训练日不参与 CV |
| CV 标签边界 | 最后 CV 日的 T+1..T+5 标签最晚落在 2025-12-31，不进入 2026 OOS |
| OOS | 2026-01-05～2026-11-02，199 日 |
| purge | **5 个交易日** |
| 成本 | 0.2%，仅用于 secondary top30 net；不参与主闸门 |
| S/T | 不接入；不做 Y&S、不做 T 门控 |

- 数据/因子集合发生变化即视为新实验，必须重写预注册；运行时应把
  `dataset_sha256` 与排序后的 `factors_sha256` 写入 JSON。
- 本实验不重跑全样本面板；直接复用同一 `x`/`days`/`ret`/`b`/`U` 行索引。

## 2. 单臂定义

对每个候选因子 \(f\)，只加这一项：

```text
r_ma = x_ma60 - 0.5
r_f  = x_f    - 0.5
score(λ) = r_ma + λ * r_f
```

- `x_ma60` 是 `c_ma60_bias` 的当日截面百分位；`x_f` 是候选因子的当日截面百分位。
- 中心化到 `[-0.5, +0.5]`，使 λ 的量纲可比；λ=0 时严格退化为 ma60 单因子排序。
- λ **只允许非负**：`λ ∈ {0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0}`。
  - 不搜索负 λ；方向已由因子 spec 冻结，负 λ 属于事后翻符号。
  - λ=0 是 baseline；若某因子 CV 选择 0，则该因子不构成增量。
- 每日按 `score` 降序取 top30；并列按板块 code 升序。
- 每个臂只加 **一个** 因子，禁止两因子交互、禁止簇均值、禁止 9 簇 logistic。

## 3. 候选因子

- 主集合：`WEIGHTED_KEYS` 全部 **47** 个，不因历史 OOS 表现剔除。
- `b_vol20`、`c_atr14_pct` 是低波/低 ATR 风险代理（direction −1），预先标记为
  **非 alpha 诊断**：即使它们过闸，也只能作为风险/波动诊断，不能作为生产
  alpha 因子上线；此标记来自既有方向核对，不按本轮 OOS 调整。
- 因子方向完全沿用 `x` 的 direction-adjusted 值；不按 OOS 结果翻转。
- 因子集合与 `WEIGHTED_KEYS` 的排序哈希写入 JSON；若运行时集合不一致，脚本必须
  直接失败，不静默少测/多测。

## 4. CV：只用训练段选 λ（含 OOS 边界隔离）

- 先构造 **`cv_days = train_days[:-5]`**（351 日）：最后 5 个训练日整体不参与 CV。
  这样 CV 验证段的 T+1..T+5 标签最晚只到 2025-12-31，不会伸进 2026 OOS。
- 4 折，位置沿用 40% / 55% / 70% / 85%；每折验证 15%。
- 每折 `tr_days = cv_days[:cut-5]`，`val_days = cv_days[cut:end]`；
  `cut` 前最后 5 个训练日剔除，防止 T+5 标签伸入验证段。
- **fail-fast 断言**：对每个 `val_days` 末端日期计算 T+5 标签末端，
  必须 ≤ 2025-12-31；任何验证日与 2026 OOS 日期相交，脚本直接报错退出。
- λ 选择指标：**验证段逐日 precision@30 的均值**；U5 每日正例数为 30，
  因此同一天 precision@30 = recall@30，不另造加权。
- 每个因子独立选 λ；不回看 OOS、不看 2026。
- 并列规则：CV 均值差在 `1e-9` 内取 **较小 λ**（更靠近 ma60）；
  若最优是 λ=0，则该因子记为“无增量”，不再进入 OOS 候选。
- 最终没有模型拟合；λ 冻结后直接用于 OOS。**不做 train 重新拟合、不做权重学习。**
- CV 逐折读数与最终选择写入 JSON；CV 只用于选 λ，不用于声称显著。

## 5. OOS 主检验

- 每个因子只跑 **一个** 由 CV 冻结的 λ；**不在 OOS 上扫 λ**。
- 每日对候选与 ma60 各取 top30，计算：
  - `hit = |top30 ∩ y_set|`；
  - `precision@30 = hit / 30`；U5 下同时记录 recall。
- 主统计量：逐日配对差
  `Δ_t = precision_candidate(t) - precision_ma60(t)`；
  - 只用 OOS 199 日，日期交集内配对；
  - `block_bootstrap_stats`，块长 **5**，2000 次，seed **42**；
  - 记录 `mean_pp`、`ci95_pp`、`p_gt0`、`p_lt0`、`n_days`。
- 多重比较：47 个因子的 `p_gt0` 一次 **BH-FDR**；记录 `q_BH`。
- 主闸门（全部满足）：
  1. `λ_selected > 0`；
  2. `Δ > 0`；
  3. `CI95` 下界 > 0；
  4. BH `q < 0.10`。
- 若某因子 CV 选到 λ=0，按“无增量”处理，OOS 的 `Δ=0`、`p_gt0=1`，仍计入
  47 个 BH 家族，避免按数据删臂。
- secondary（只描述、不参与闸门）：
  - top30 net = 个股前向收益 − 同日全宇宙等权基准 − 0.2%；
  - rankIC（候选分数 vs U5）；
  - 2024/2025/2026 分年、bull/bear 分 regime 描述。
- **不做**：S 过滤、T 映射、Y&S、top5 收益、Node 6 判定；这些不是本实验口径。

## 6. 判定与停止

- **无因子过闸**：
  - 记录“ma60 锚定单因子扫描无增量”；
  - 停止本阶梯，不扩展 λ 网格、不翻符号、不追加新因子、不改 CV 折。
- **有因子过闸**：
  - 只记录为“值得下一轮前瞻/独立数据确认”；
  - 不自动替换生产 ma60；不进入 shadow；不改 `_pre_rank_features`；
  - 下一轮必须另写确认性预注册，使用未参与本轮选择的数据。
- **风险因子过闸**（`b_vol20`/`c_atr14_pct`）：
  - 记录为风险/波动诊断，不构成生产 alpha 结论；仍需独立经济验证。

## 7. 产物与状态

本轮只写预注册，**不跑全量**。计划产物：

- 脚本：`scripts/audit_node2_ma60_anchored_lambda.py`（尚未创建/执行）
- JSON：`data/_replay/node2_ma60_anchored_lambda.json`
- 报告：`docs/got/plans/GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_REPORT_20261127.md`

JSON 至少包含：

```text
meta: status, created_at, dataset_sha256, factors_sha256, k, purge_days,
      train/oos windows, cv_days, cv_last_date, cv_label_end_max,
      lambda_grid, n_factors
per_factor: key, direction_note, cv_folds, cv_mean_precision, lambda_selected,
            oos_daily_hits, delta_mean_pp, ci95_pp, p_gt0, q_bh,
            secondary_net, rank_ic
summary: tested, pass_count, decision
```

- 运行前必须确认预注册已存在；运行后只回填读数，不改定义。
- 若后续只做 smoke，`--max-days` 只能验证接线，不得用于选 λ 或读 OOS 主结论。

## 8. 限制（预先登记）

1. **2026 已被前序研究看过**：本轮即使预注册，仍是 exploratory，不是新鲜确认性 OOS。
2. **47 因子 × 1 个 CV 选择 λ**：CV 选择本身可能过拟合训练折；OOS 只跑一次，
   但仍不能消除候选集选择的历史偏差。
3. **x 是 midrank 面板，缺失填 0.5**：缺失因子在 score 中为中性；ma60 缺失也会
   落在 0.5，实验不能恢复原始缺失语义。若某日有效行不足 30，跳过该日并记录。
4. **λ 网格离散**：只覆盖 0–3；更大 λ 的效果未测，不能事后补点。
5. **U5 是波动归一化目标**：低波/低 ATR 因子可能因分母获得高命中，不能直接当
   alpha；已预标记风险代理。
6. **不含 S/T**：本实验只回答 Node 2 排序召回；不回答持仓、执行、T 门控。
7. **ma60 是现任主键**：任何结论都是“相对 ma60 的增量”，不是“绝对最优因子”。
8. **CV 只覆盖 `train_days[:-5]`**：最后 5 个训练日的 T+5 标签伸入 2026 OOS，
   故整体排除出 CV；这是 OOS 标签隔离，不是额外调参。OOS 标签来自 2026 OOS
   日自身的前向收益，与这 5 天无关。

## 9. 复现形态（已执行）

```bash
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe \
  scripts/audit_node2_ma60_anchored_lambda.py \
  --json data/_replay/node2_ma60_anchored_lambda.json
```

- 运行前冻结：本文件定义不再改动；运行后只在报告/JSON 回填读数。
- 运行后：只回填 JSON/报告，不改 λ 网格、因子集、OOS 窗口、K、purge、BH 家族、
  `cv_days` 边界隔离。
